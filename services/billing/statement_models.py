"""Public call identifiers paired with the model name recorded at settlement."""

from models.config import AiModelConfig
from services.platform.catalog import public_model_labels


async def statement_model_aliases(config_ids):
    ids = {config_id for config_id in config_ids if config_id is not None}
    rows = await AiModelConfig.filter(id__in=ids).values_list('id', 'public_alias', 'api_protocol', 'video_model_type')
    return {config_id: (alias, protocol == 'autodl' or kind == 'minimax_h3_autodl')
            for config_id, alias, protocol, kind in rows}


def statement_model_fields(config_id, name, upstream, aliases, *, personal=False):
    alias, private_channel = aliases.get(config_id, (None, False))
    private_channel = private_channel or 'autodl' in (name or '').lower()
    name, alias = public_model_labels(name, alias, private_channel=private_channel)
    # Upstream identifiers may be private deployment or workflow IDs.
    if personal and name:
        private_identifier = name == upstream and name != alias and (private_channel or config_id not in aliases)
        if private_identifier or name.lower().startswith(('ep-', 'http://', 'https://')):
            name = None
    if config_id is not None:
        identifier = alias or f'nv-{config_id}'
    else:
        identifier = None if personal else upstream
    return {'model_config_id': config_id, 'model_name': name or None, 'model': identifier or None}
