"""Read actual balance deductions without changing billing or exposing model configuration."""

import csv
import io
from datetime import timedelta
from decimal import Decimal

from tortoise.functions import Count, Sum
from tortoise.expressions import Subquery

from auth.models import BalanceTransaction, PhoneIdentity, UserWallet, User
from config import settings
from services.billing.dates import billing_day_start
from services.billing.pricing import snapshot_discount
from services.billing.statement_models import statement_model_aliases, statement_model_fields
from models.usage_record import ModelUsageRecord
from schemas.billing import MonthlyStatementQuery, StatementFilters, StatementRowOut
from utils.enums import AiTaskTypeEnum, TaskStatusEnum
from utils.messages import localized_message


SAFE_USAGE_FIELDS = ('input_tokens', 'output_tokens', 'image_count', 'input_image_count',
                     'output_tier_counts', 'layer_decomposition', 'seconds', 'resolution', 'clarity', 'fps', 'duration_seconds', 'missing_usage')
STATEMENT_BATCH_SIZE = 500


def money(value) -> str:
    return format(Decimal(value or 0), '.6f')


async def transaction_batches(query):
    next_batch = query
    while batch := await next_batch.order_by('-id').limit(STATEMENT_BATCH_SIZE):
        yield batch
        next_batch = query.filter(id__lt=batch[-1].id)


async def user_names(ids: set[int] | None = None, *, phone_owner: int | None = None) -> dict[int, str]:
    users = User.all().order_by('id') if ids is None else User.filter(id__in=ids)
    phones = PhoneIdentity.all() if ids is None else PhoneIdentity.filter(user_id__in=ids)
    if phone_owner is not None:
        phones = phones.filter(user_id=phone_owner)
    masked = dict(await phones.values_list('user_id', 'masked_phone'))
    names = {}
    for user_id, username, nickname in await users.values_list('id', 'username', 'nickname'):
        if username.startswith('phone-') and nickname in ('', '手机用户'):
            name = localized_message('手机用户')
        elif not nickname and username.startswith('qiling-'):
            name = localized_message('微信用户')
        else:
            name = nickname or username
        phone = masked.get(user_id)
        names[user_id] = f'{name} {phone}' if phone and phone not in name else name
    return names


class BillingStatements:
    async def parties(self) -> dict:
        users = await user_names()
        # Historical attribution remains searchable after a user account is removed.
        actors = await ModelUsageRecord.filter(user_id__not_isnull=True).distinct().values_list('user_id', flat=True)
        accounts = await BalanceTransaction.filter(type='consume').distinct().values_list('account_user_id', flat=True)
        for user_id in set(actors).union(accounts).difference(users):
            users[user_id] = localized_message('已删除用户')
        return {'users': [{'id': id, 'name': name} for id, name in users.items()]}

    async def query(self, filters: StatementFilters):
        snapshot_id = filters.snapshot_id
        if snapshot_id is None:
            latest = await BalanceTransaction.all().order_by('-id').first()
            snapshot_id = latest.id if latest else 0
        query = BalanceTransaction.filter(type='consume', id__lte=snapshot_id)
        if filters.account_user_id is not None:
            query = query.filter(account_user_id=filters.account_user_id)
        if filters.user_id is not None:
            usages = ModelUsageRecord.filter(user_id=filters.user_id)
            query = query.filter(usage_record_id__in=Subquery(usages.values('id')))
        if filters.start_date:
            query = query.filter(created_at__gte=billing_day_start(filters.start_date))
        if filters.end_date:
            query = query.filter(created_at__lt=billing_day_start(filters.end_date + timedelta(days=1)))
        return query, snapshot_id

    async def rows(self, transactions: list[BalanceTransaction], *, personal_user_id: int | None = None) -> list[StatementRowOut]:
        ids = [t.usage_record_id for t in transactions if t.usage_record_id is not None]
        usages = {u.id: u for u in await ModelUsageRecord.filter(id__in=ids)}
        account_ids = {t.account_user_id for t in transactions}
        actor_ids = {u.user_id for u in usages.values() if u.user_id is not None}
        users = await user_names(account_ids | actor_ids, phone_owner=personal_user_id)
        aliases = await statement_model_aliases(u.model_config_id for u in usages.values())
        rows = []
        for t in transactions:
            u = usages.get(t.usage_record_id)
            status = u.status if u else None
            rows.append(StatementRowOut(
                id=t.id, created_at=t.created_at.astimezone(settings.tz).strftime(settings.DATETIME_FORMAT),
                account_user_id=t.account_user_id, account_name=users.get(t.account_user_id, localized_message('已删除用户')),
                user_id=u.user_id if u else None,
                user_name=users.get(u.user_id, localized_message('已删除用户')) if u and u.user_id else None,
                novel_id=u.novel_id if u else None,
                novel_name=None,
                usage_record_id=t.usage_record_id, billing_type=u.billing_type if u else None,
                **statement_model_fields(u.model_config_id if u else None, u.model_name if u else None,
                                         u.model if u else None, aliases, personal=personal_user_id is not None),
                discount=snapshot_discount(u.pricing_snapshot) if u else None,
                task_type=u.task_type if u else None, task_status=status, video_id=u.video_id if u else None,
                usage={k: u.usage[k] for k in SAFE_USAGE_FIELDS if k in (u.usage or {})} if u else {},
                cost=money(-t.change_amount), balance_after=money(t.balance_after),
            ))
        return rows

    async def list(self, filters: StatementFilters, page: int, page_size: int, *, personal_user_id: int | None = None) -> dict:
        query, snapshot_id = await self.query(filters)
        totals = (await query.annotate(total=Sum('change_amount'), count=Count('id')).values('total', 'count'))[0]
        count = totals['count']
        transactions = await query.order_by('-id').offset((page - 1) * page_size).limit(page_size)
        account = await UserWallet.get_or_none(user_id=filters.account_user_id) if filters.account_user_id else None
        return {'items': await self.rows(transactions, personal_user_id=personal_user_id), 'snapshot_id': snapshot_id,
                'summary': {'total_cost': money(-Decimal(totals['total'] or 0)), 'total_transactions': count,
                            'account_balance': money(account.balance) if account else None},
                'pagination': {'total': count, 'page': page, 'page_size': page_size,
                               'pages': (count + page_size - 1) // page_size}}

    async def by_model(self, filters: MonthlyStatementQuery, *, personal=False) -> dict:
        query, _ = await self.query(filters.statement_filters())
        groups = {}
        unknown = statement_model_fields(None, None, None, {}, personal=personal)
        # SQLite stores ledger amounts as decimal strings. Sum as Decimal to preserve each microyuan.
        async for batch in transaction_batches(query.only('id', 'usage_record_id', 'change_amount')):
            usage_ids = {t.usage_record_id for t in batch if t.usage_record_id is not None}
            usages = await ModelUsageRecord.filter(id__in=usage_ids).only('id', 'model_config_id', 'model_name', 'model')
            aliases = await statement_model_aliases(u.model_config_id for u in usages)
            models = {
                u.id: statement_model_fields(u.model_config_id, u.model_name, u.model, aliases, personal=personal)
                for u in usages
            }
            for t in batch:
                fields = models.get(t.usage_record_id, unknown)
                config_id = fields['model_config_id']
                legacy_id = (fields['model'] or fields['model_name']) if config_id is None else None
                key = (config_id, legacy_id)
                if key not in groups:
                    # Newest transaction supplies the label if a configuration was renamed.
                    groups[key] = {**fields, 'total_cost': Decimal(0), 'total_transactions': 0}
                group = groups[key]
                group['total_cost'] -= t.change_amount
                group['total_transactions'] += 1
        items = sorted(groups.values(), key=lambda group: group['total_cost'], reverse=True)
        for item in items:
            item['total_cost'] = money(item['total_cost'])
        return {'month': filters.month, 'items': items}

    async def export(self, filters: StatementFilters):
        query, _ = await self.query(filters)
        headers = ('流水号', '时间（北京时间）', '账户用户编号', '账户', '用户编号', '用户', '项目编号', '项目',
                   '账单号', '费用类别', '任务', '任务状态', '视频编号', '用量', '实际扣款（元）', '扣后账户余额（元）',
                   '模型配置编号', '模型名称', '模型标识', '折扣倍数')
        yield '\ufeff' + self.csv_row([localized_message(h) for h in headers])
        async for batch in transaction_batches(query):
            for row in await self.rows(batch):
                category = {'text': '文本', 'image': '生图', 'video': '视频', 'media_processing': '画质增强', 'asr': '语音识别', 'voice_design': '音色设计'}.get(row.billing_type)
                task = AiTaskTypeEnum(row.task_type).nickname if row.task_type in AiTaskTypeEnum.values() else ''
                status = TaskStatusEnum(row.task_status).nickname if row.task_status in TaskStatusEnum.values() else localized_message('未记录')
                yield self.csv_row([row.id, row.created_at, row.account_user_id, row.account_name, row.user_id, row.user_name,
                    row.novel_id, row.novel_name, row.usage_record_id, localized_message(category) if category else '',
                    localized_message(task), localized_message(status), row.video_id, self.usage_text(row), Decimal(row.cost), Decimal(row.balance_after),
                    row.model_config_id, row.model_name, row.model, row.discount])

    @staticmethod
    def usage_text(row: StatementRowOut) -> str:
        u = row.usage
        if row.billing_type == 'text':
            return f"input_tokens={u.get('input_tokens', 0)}, output_tokens={u.get('output_tokens', 0)}"
        if row.billing_type == 'image':
            return f"{u.get('image_count', 0)} {localized_message('张')} {u.get('clarity', '')}"
        seconds = u.get('seconds', u.get('duration_seconds'))
        return f"{seconds}s {u.get('resolution', '')}".strip() if seconds is not None else ''

    @staticmethod
    def csv_row(values: list) -> str:
        # Customer-controlled labels must not become executable spreadsheet formulas.
        def safe(value):
            if value is None:
                return ''
            if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@', '\t', '\r', '\n')):
                return "'" + value
            return value
        stream = io.StringIO(newline='')
        csv.writer(stream).writerow([safe(v) for v in values])
        return stream.getvalue()


billing_statements = BillingStatements()
