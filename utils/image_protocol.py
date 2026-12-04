from enum import StrEnum


class ImageApiProtocol(StrEnum):
    """Supported image-generation wire protocols."""

    openai_compatible = "openai_compatible"
    openrouter_compatible = "openrouter_compatible"
    volcengine_ark = "volcengine_ark"
    novelvids = "novelvids"
    sd25_metered = "sd25_metered"
    sd25_flat = "sd25_flat"
    router_team = "router_team"
    openai_video = "openai_video"
    guangying_fixed = "guangying_fixed"
    unified_video = "unified_video"
    minimax = "minimax"
    h3_standard = "h3_standard"
    autodl = "autodl"
    dashscope = "dashscope"
    volcengine_mediakit = "volcengine_mediakit"
    volcengine_openspeech = "volcengine_openspeech"
