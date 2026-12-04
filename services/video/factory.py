"""配置驱动的视频生成器注册工厂。"""

from __future__ import annotations

from utils.messages import localized_message

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import HTTPException

from models.config import AiModelConfig
from services.video.autodl import AutoDLVideoGenerator
from services.video.guangying import GuangyingGenerator
from services.video.base import BaseVideoGenerator
from services.video.capabilities import capabilities_for
from services.video.minimax import MiniMaxH3Generator
from services.video.router_team import RouterTeamGenerator
from services.video.sd25 import SD25Generator
from services.video.seedance import SeedanceGenerator
from services.video.unified import OpenAIVideoGenerator, UnifiedVideoGenerator
from services.video.h3_standard import StandardH3Generator
from services.video.wan import Wan3Generator
from utils.enums import VideoGenerationModelTypeEnum, VideoModelTypeEnum
from utils.image_protocol import ImageApiProtocol


GeneratorBuilder = Callable[[AiModelConfig], BaseVideoGenerator]


@dataclass(frozen=True)
class VideoGeneratorAdapterSpec:
    builder: GeneratorBuilder
    record_model_type: VideoModelTypeEnum


class VideoGeneratorFactory:
    """由 video_model_type 选择供应商适配器，不依赖模型名称猜测。"""

    def __init__(
        self,
        registry: dict[VideoGenerationModelTypeEnum, VideoGeneratorAdapterSpec],
        protocol_registry: dict[ImageApiProtocol, GeneratorBuilder] | None = None,
    ):
        self._registry = dict(registry)
        self._protocol_registry = dict(protocol_registry or {})

    @property
    def registered_model_types(self) -> frozenset[VideoGenerationModelTypeEnum]:
        """返回已经可由 Factory 创建生成器的模型类型。"""
        return frozenset(self._registry)

    def validate_model_type(
        self,
        model_type: str | VideoGenerationModelTypeEnum | None,
    ) -> None:
        """确保后台可选模型已注册具体请求适配器。"""
        try:
            normalized = VideoGenerationModelTypeEnum(model_type)
            self._registry[normalized]
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=localized_message('该视频模型尚未配置请求适配器')) from exc

    def create(self, config: AiModelConfig) -> BaseVideoGenerator:
        capabilities_for(config.video_model_type, config.api_protocol)
        self.validate_model_type(config.video_model_type)
        model_type = VideoGenerationModelTypeEnum(config.video_model_type)
        spec = self._registry[model_type]
        builder = self._protocol_registry.get(config.api_protocol, spec.builder)
        return builder(config)

    def record_model_type(
        self,
        model_type: str | VideoGenerationModelTypeEnum,
    ) -> VideoModelTypeEnum:
        self.validate_model_type(model_type)
        return self._registry[VideoGenerationModelTypeEnum(model_type)].record_model_type


video_generator_factory = VideoGeneratorFactory({
    VideoGenerationModelTypeEnum.jm_sd_25: VideoGeneratorAdapterSpec(SD25Generator, VideoModelTypeEnum.seedance),
    VideoGenerationModelTypeEnum.jm_sd_25_flash: VideoGeneratorAdapterSpec(SD25Generator, VideoModelTypeEnum.seedance),
    VideoGenerationModelTypeEnum.sd25_full: VideoGeneratorAdapterSpec(SD25Generator, VideoModelTypeEnum.seedance),
    VideoGenerationModelTypeEnum.muse_video: VideoGeneratorAdapterSpec(RouterTeamGenerator, VideoModelTypeEnum.muse),
    VideoGenerationModelTypeEnum.grok_imagine_video_1_5: VideoGeneratorAdapterSpec(RouterTeamGenerator, VideoModelTypeEnum.grok),
    VideoGenerationModelTypeEnum.openai_video: VideoGeneratorAdapterSpec(OpenAIVideoGenerator, VideoModelTypeEnum.sora2),
    VideoGenerationModelTypeEnum.seedance_2: VideoGeneratorAdapterSpec(
        SeedanceGenerator, VideoModelTypeEnum.seedance
    ),
    VideoGenerationModelTypeEnum.seedance_2_fast: VideoGeneratorAdapterSpec(
        SeedanceGenerator, VideoModelTypeEnum.seedance
    ),
    VideoGenerationModelTypeEnum.seedance_2_mini: VideoGeneratorAdapterSpec(
        SeedanceGenerator, VideoModelTypeEnum.seedance
    ),
    VideoGenerationModelTypeEnum.seedance_2_5: VideoGeneratorAdapterSpec(
        SeedanceGenerator, VideoModelTypeEnum.seedance
    ),
    VideoGenerationModelTypeEnum.seedance_2_5_flash: VideoGeneratorAdapterSpec(
        SeedanceGenerator, VideoModelTypeEnum.seedance
    ),
    VideoGenerationModelTypeEnum.minimax_h3: VideoGeneratorAdapterSpec(
        MiniMaxH3Generator, VideoModelTypeEnum.minimax
    ),
    VideoGenerationModelTypeEnum.seedance_2_5_guangying_fixed: VideoGeneratorAdapterSpec(
        GuangyingGenerator, VideoModelTypeEnum.seedance
    ),
    VideoGenerationModelTypeEnum.seedance_2_5_guangying_97: VideoGeneratorAdapterSpec(
        GuangyingGenerator, VideoModelTypeEnum.seedance
    ),
    VideoGenerationModelTypeEnum.minimax_h3_autodl: VideoGeneratorAdapterSpec(
        AutoDLVideoGenerator, VideoModelTypeEnum.minimax
    ),
    VideoGenerationModelTypeEnum.wan_3: VideoGeneratorAdapterSpec(
        Wan3Generator, VideoModelTypeEnum.wan
    ),
}, protocol_registry={ImageApiProtocol.h3_standard: StandardH3Generator, ImageApiProtocol.unified_video: UnifiedVideoGenerator, ImageApiProtocol.novelvids: UnifiedVideoGenerator})
