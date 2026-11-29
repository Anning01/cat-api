from datetime import datetime, timezone
from decimal import Decimal

from httpx import ASGITransport, AsyncClient
from tortoise.timezone import get_default_timezone, get_use_tz

from auth.deps import AuthContext, get_auth_context
from auth.models import BalanceTransaction, PhoneIdentity, UserWallet, User
from models.config import AiModelConfig
from models.usage_record import ModelUsageRecord
from schemas.billing import StatementFilters
from services.billing.statements import billing_statements


async def test_actual_deductions_are_scoped_and_exportable():
    user = await User.create(username='ledger-user')
    wallet = await UserWallet.create(user=user, balance=Decimal('9.876544'))
    other = await User.create(username='other')
    usage = await ModelUsageRecord.create(novel_id=0, task_type=1, billing_type='text',
        model='test', user_id=user.id, account_user_id=user.id, usage={'input_tokens': 7, 'secret': 'hidden'})
    await BalanceTransaction.create(account_user_id=user.id, type='consume', change_amount=Decimal('-0.123456'),
        balance_after=wallet.balance, usage_record_id=usage.id)
    await BalanceTransaction.create(account_user_id=other.id, type='consume', change_amount=-2, balance_after=0)
    await BalanceTransaction.create(account_user_id=user.id, type='topup', change_amount=10, balance_after=10)
    filters = StatementFilters(account_user_id=user.id, user_id=user.id)
    result = await billing_statements.list(filters, 1, 20)
    assert result['summary'] == {'total_cost': '0.123456', 'total_transactions': 1, 'account_balance': '9.876544'}
    assert result['items'][0].usage == {'input_tokens': 7}
    exported = ''.join([chunk async for chunk in billing_statements.export(filters)])
    assert '0.123456' in exported and 'hidden' not in exported
    assert await UserWallet.get(user_id=user.id).values_list('balance', flat=True) == Decimal('9.876544')


async def test_expiration_cleans_only_old_invalid_orders():
    from datetime import timedelta
    from auth.models import RechargeOrder
    from controllers.account import account_controller
    from tortoise.timezone import now as tz_now

    user = await User.create(username='orders')
    for status in ('expired', 'closed', 'failed', 'paid', 'pending'):
        order = await RechargeOrder.create(account_user_id=user.id, user_id=1, amount=10,
            out_trade_no=status, status=status, expires_at=tz_now() - timedelta(days=10))
        await RechargeOrder.filter(id=order.id).update(created_at=tz_now() - timedelta(days=10))
    await RechargeOrder.create(account_user_id=user.id, user_id=1, amount=10, out_trade_no='recent', status='expired')
    await account_controller.cleanup_recharge_orders()
    assert await RechargeOrder.all().count() == 2
    assert await RechargeOrder.filter(out_trade_no='recent').exists()
    assert await RechargeOrder.get(out_trade_no='paid').values_list('status', flat=True) == 'paid'


async def test_statement_routes_require_super_admin():
    from main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        assert (await client.get('/api/billing/statements')).json()['code'] == 401
        app.dependency_overrides[get_auth_context] = lambda: AuthContext()
        try:
            assert (await client.get('/api/billing/statements')).json()['code'] == 403
            app.dependency_overrides[get_auth_context] = lambda: AuthContext(is_super_admin=True)
            result = await client.get('/api/billing/statements')
            assert result.status_code == 200 and result.json()['data']['summary']['total_cost'] == '0.000000'
            assert (await client.get('/api/billing/statements?start_date=2026-11-13&end_date=2026-11-01')).json()['code'] == 422
        finally:
            app.dependency_overrides.clear()


async def test_statement_identity_model_and_checkout_discount(monkeypatch):
    from main import app

    owner = await User.create(username='phone-owner', nickname='手机用户')
    caller = await User.create(username='phone-caller', nickname='手机用户')
    for user, phone in ((owner, '138****0001'), (caller, '139****0002')):
        await PhoneIdentity.create(user=user, masked_phone=phone, phone_hash=f'private-phone-hash-{user.id}')
    config = await AiModelConfig.create(name='改名后的模型', public_alias='model-primary',
        task_type=7, model='ep-private', base_url='https://private.invalid', api_key='private-config-key',
        pricing={'type': 'text', 'discount': '0.9'})
    expected_rows = []
    for snapshot, discount in (({'type': 'text', 'discount': '0.8'}, '0.8'), ({'type': 'text'}, '1'), (None, None)):
        usage = await ModelUsageRecord.create(novel_id=0, task_type=7, billing_type='text', user_id=caller.id,
            account_user_id=owner.id, model=config.model, model_name='成交时模型名',
            model_config_id=config.id, pricing_snapshot=snapshot)
        transaction = await BalanceTransaction.create(type='consume', change_amount=-1,
            balance_after=0, account_user_id=owner.id, usage_record_id=usage.id)
        expected_rows.append((transaction.id, usage.id, discount))
    monkeypatch.setitem(app.dependency_overrides, get_auth_context, lambda: AuthContext(user=owner, is_super_admin=True))
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        parties = (await client.get('/api/billing/statements/parties')).json()['data']['users']
        names = {p['id']: p['name'] for p in parties}
        assert '138****0001' in names[owner.id] and '139****0002' in names[caller.id]
        response = await client.get('/api/billing/statements', params={'user_id': caller.id})
        rows = {row['id']: row for row in response.json()['data']['items']}
        for transaction_id, usage_id, discount in expected_rows:
            row = rows[transaction_id]
            assert (row['account_user_id'], row['user_id']) == (owner.id, caller.id)
            assert (row['account_name'], row['user_name']) == (names[owner.id], names[caller.id])
            assert (row['usage_record_id'], row['model_config_id']) == (usage_id, config.id)
            assert (row['model_name'], row['model'], row['discount']) == ('成交时模型名', 'model-primary', discount)
        exported = (await client.get('/api/billing/statements/export')).text
        assert all(value in exported for value in ('成交时模型名', 'model-primary', '0.8', '139****0002'))
        assert all(secret not in response.text + exported for secret in ('private-phone-hash', 'private-config-key'))
        monkeypatch.setitem(app.dependency_overrides, get_auth_context, lambda: AuthContext(user=owner))
        mine = await client.get('/api/billing/mine')
        assert len(mine.json()['data']['items']) == len(expected_rows)
        assert '139****0002' not in mine.text and 'ep-private' not in mine.text


async def test_model_totals_use_wallet_deductions_for_the_full_beijing_month(monkeypatch):
    from main import app

    monkeypatch.setattr('services.billing.statements.STATEMENT_BATCH_SIZE', 2)
    owner = await User.create(username='wallet-owner')
    other = await User.create(username='other-wallet')
    records = []
    for config_id, name in ((41, '同名模型'), (41, '改名后的模型'), (42, '同名模型')):
        records.append(await ModelUsageRecord.create(novel_id=0, task_type=7, billing_type='text',
            model_name=name, model='hidden-channel', model_config_id=config_id, user_id=owner.id, cost=99))

    async def transaction(account, usage, amount, utc, kind='consume'):
        row = await BalanceTransaction.create(type=kind, account_user_id=account.id, change_amount=amount,
            balance_after=0, usage_record_id=usage.id if usage else None)
        # SQLite compares timestamp text. Store the same time zone as normal ORM writes.
        zone = timezone.utc if get_use_tz() else get_default_timezone()
        instant = datetime.fromisoformat(utc + '+00:00').astimezone(zone)
        await BalanceTransaction.filter(id=row.id).update(created_at=instant)

    await transaction(owner, records[0], -7, '2026-10-31T15:59:59.999999')
    await transaction(owner, records[0], '-0.123456', '2026-10-31T16:00:00')
    await transaction(owner, records[1], '-0.000001', '2026-11-30T15:59:59.999999')
    await transaction(other, records[2], '-1.01', '2026-11-12T12:00:00')
    await transaction(other, None, '-2.5', '2026-11-11T12:00:00')
    await transaction(owner, records[1], -5, '2026-11-30T16:00:00')
    await transaction(owner, records[0], 8, '2026-11-01T16:00:00', 'topup')
    admin = '/api/billing/statements/by-model'
    mine = '/api/billing/mine/by-model'
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        monkeypatch.setitem(app.dependency_overrides, get_auth_context, lambda: AuthContext(user=owner, is_super_admin=True))
        details = (await client.get('/api/billing/statements', params={
            'start_date': '2026-11-01', 'end_date': '2026-11-30', 'page_size': 1})).json()['data']
        assert len(details['items']) == 1 and details['pagination']['total'] == 4
        response = await client.get(admin, params={'month': '2026-11'})
        assert response.headers['cache-control'] == 'no-store'
        data = response.json()['data']
        assert data['month'] == '2026-11'
        totals = {row['model_config_id']: (row['total_cost'], row['total_transactions']) for row in data['items']}
        assert len(data['items']) == 3
        assert totals == {41: ('0.123457', 2), 42: ('1.010000', 1), None: ('2.500000', 1)}
        assert next(row['model_name'] for row in data['items'] if row['model_config_id'] == 41) == '改名后的模型'
        assert sum(Decimal(cost) for cost, _ in totals.values()) == Decimal(details['summary']['total_cost'])
        scoped = await client.get(admin, params={'month': '2026-11', 'account_user_id': other.id, 'user_id': owner.id})
        assert [row['model_config_id'] for row in scoped.json()['data']['items']] == [42]
        assert (await client.get(admin, params={'month': '2026-13'})).json()['code'] == 422
        monkeypatch.setitem(app.dependency_overrides, get_auth_context, lambda: AuthContext(user=owner))
        assert (await client.get(admin, params={'month': '2026-11'})).json()['code'] == 403
        personal = await client.get(mine, params={'month': '2026-11', 'account_user_id': other.id, 'user_id': other.id})
        items = personal.json()['data']['items']
        assert [(row['model_config_id'], row['total_cost']) for row in items] == [(41, '0.123457')]
        assert 'hidden-channel' not in personal.text
