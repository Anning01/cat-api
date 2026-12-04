
from utils.messages import localized_message
import re
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, SecretStr, field_validator

from auth.deps import AuthContext, get_auth_context, require_user, require_super_admin
from config import settings
from controllers.config import ai_model_config_controller, general_config_controller
from models.config import AiModelConfig
from schemas.config import (
    AiModelConfigCreate,
    AiModelConfigOut,
    AiModelConfigPatch,
    AiModelConfigUpdate,
    GeneralConfigOut,
    GeneralConfigUpdate,
    LocaleOut,
    ImageGenerationModelOut,
    VideoGenerationModelOut,
)
from tortoise.expressions import Q
from utils.enums import (
    AssetTypeEnum,
    AiTaskTypeEnum,
    ImageSourceEnum,
    TaskStatusEnum,
    VideoGenerationModelTypeEnum,
    ImageModelTypeEnum,
    WorkflowStatus,
)
from utils.page import QueryParams, get_list_params
from utils.response_format import PaginationResponse, ResponseSchema
from schemas.platform_billing import PlatformAccountOut

router = APIRouter()

# 模型能力/枚举清单不含密钥，登录用户（含创作者/查看者）可读，供工作台使用
_LOGGED_IN = Depends(get_auth_context)
_ADMIN = Depends(require_super_admin)


def _check_config_ownership(instance: AiModelConfig, ctx: AuthContext) -> None:
    """Only administrators may update platform configuration."""
    if instance.scope == "studio_platform":
        raise HTTPException(409, localized_message("请通过平台同步管理此模型"))
    if ctx.user is None or ctx.is_super_admin:
        return
    raise HTTPException(403, "仅超级管理员可执行此操作")


def _check_config_read_access(instance: AiModelConfig, ctx: AuthContext) -> None:
    """Only administrators may read platform configuration."""
    if ctx.user is None or ctx.is_super_admin:
        return
    raise HTTPException(403, "仅超级管理员可执行此操作")


def _mask_official_key(item: AiModelConfigOut, ctx: AuthContext) -> AiModelConfigOut:
    """Keys are visible only in administrator configuration views."""
    if item.api_protocol == "h3_standard":
        item.base_url = item.model = item.api_key = None
    if item.scope == "studio_platform" or (ctx.user is not None and not ctx.is_super_admin and item.scope == "official"):
        item.api_key = None
    return item


class ChannelDiscovery(BaseModel):
    base_url: str = Field(min_length=1, max_length=500)
    api_key: SecretStr


class ChannelImport(BaseModel):
    template: AiModelConfigCreate
    models: list[str] = Field(min_length=1, max_length=100)


@router.post("/channel/models", summary="读取上游模型目录")
async def channel_models(body: ChannelDiscovery, ctx: AuthContext = _ADMIN):
    from services.platform.channel_models import discover_models
    return ResponseSchema(data=await discover_models(body.base_url, body.api_key.get_secret_value()))


@router.post("/channel/import", summary="按同一配置导入多个上游模型")
async def channel_import(body: ChannelImport, ctx: AuthContext = _ADMIN):
    from services.platform.channel_models import import_models
    return ResponseSchema(data=await import_models(body.template, body.models))


@router.post("", summary="创建模型配置", response_model=ResponseSchema[AiModelConfigOut])
async def create_config(config: AiModelConfigCreate, ctx: AuthContext = _ADMIN):
    instance = await ai_model_config_controller.create(
        config,
        scope="official",
    )
    return ResponseSchema(data=_mask_official_key(AiModelConfigOut.model_validate(instance), ctx))


@router.get(
    "", summary="获取模型配置列表", response_model=ResponseSchema[PaginationResponse[AiModelConfigOut]]
)
async def get_config_list(
    params: QueryParams = Depends(get_list_params),
    ctx: AuthContext = _ADMIN,
):
    base_query = None
    result = await ai_model_config_controller.list(
        params, AiModelConfigOut, base_query=base_query
    )
    for item in result["items"]:
        _mask_official_key(item, ctx)
    return ResponseSchema(data=result)


@router.get("/enums/all", summary="模型配置枚举", response_model=ResponseSchema)
async def get_all_enums(_: AuthContext = _ADMIN):
    enums = {"task_status":TaskStatusEnum, "asset_type":AssetTypeEnum, "image_source":ImageSourceEnum,
             "workflow_status":WorkflowStatus, "ai_task_type":AiTaskTypeEnum,
             "video_model_type":VideoGenerationModelTypeEnum, "image_model_type":ImageModelTypeEnum}
    return ResponseSchema(data={key:[{"value":item.value,"label":item.nickname,"name":item.name} for item in enum]
                                for key,enum in enums.items()})


@router.get("/generation/capabilities", summary="模型参数能力", response_model=ResponseSchema)
async def get_generation_capabilities(_: AuthContext = _ADMIN):
    return ResponseSchema(data=await ai_model_config_controller.list_generation_capabilities())


@router.get("/{config_id}", summary="获取模型配置详情", response_model=ResponseSchema[AiModelConfigOut])
async def get_config(config_id: int, ctx: AuthContext = _ADMIN):
    instance = await ai_model_config_controller.get(config_id)
    _check_config_read_access(instance, ctx)
    return ResponseSchema(
        data=_mask_official_key(AiModelConfigOut.model_validate(instance), ctx)
    )


@router.put("/{config_id}", summary="全量更新模型配置", response_model=ResponseSchema[AiModelConfigOut])
async def update_config(config_id: int, config: AiModelConfigUpdate, ctx: AuthContext = _ADMIN):
    _check_config_ownership(await ai_model_config_controller.get(config_id), ctx)
    instance = await ai_model_config_controller.update(config_id, config)
    return ResponseSchema(data=_mask_official_key(AiModelConfigOut.model_validate(instance), ctx))


@router.patch("/{config_id}", summary="局部更新模型配置", response_model=ResponseSchema[AiModelConfigOut])
async def patch_config(config_id: int, config: AiModelConfigPatch, ctx: AuthContext = _ADMIN):
    instance = await ai_model_config_controller.get(config_id)
    _check_config_ownership(instance, ctx)
    instance = await ai_model_config_controller.patch(config_id, config)
    return ResponseSchema(data=_mask_official_key(AiModelConfigOut.model_validate(instance), ctx))


@router.delete("/{config_id}", summary="删除模型配置", response_model=ResponseSchema)
async def delete_config(config_id: int, ctx: AuthContext = _ADMIN):
    _check_config_ownership(await ai_model_config_controller.get(config_id), ctx)
    await ai_model_config_controller.remove(config_id)
    return ResponseSchema()


@router.post("/{config_id}/activate", summary="启用模型配置", response_model=ResponseSchema[AiModelConfigOut])
async def activate_config(config_id: int, ctx: AuthContext = _ADMIN):
    _check_config_ownership(await ai_model_config_controller.get(config_id), ctx)
    instance = await ai_model_config_controller.activate(config_id)
    return ResponseSchema(data=_mask_official_key(AiModelConfigOut.model_validate(instance), ctx))


@router.post("/{config_id}/deactivate", summary="停用模型配置", response_model=ResponseSchema[AiModelConfigOut])
async def deactivate_config(config_id: int, ctx: AuthContext = _ADMIN):
    _check_config_ownership(await ai_model_config_controller.get(config_id), ctx)
    instance = await ai_model_config_controller.deactivate(config_id)
    return ResponseSchema(data=_mask_official_key(AiModelConfigOut.model_validate(instance), ctx))
