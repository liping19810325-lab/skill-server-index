"""漫剧包状态：在 BaseState 之上加自己的业务字段。

字段按工位分段，谁产出的谁写，下游只读不猜：
  script        → title / style / shots
  image_prompt  → image_prompts   每个镜头一句正向词 + 负向词
  render        → images
  video_prompt  → video_prompts   每个镜头一段运镜描述
  video         → videos
  voice         → audios
  assemble      → package
"""
from __future__ import annotations

from typing import Annotated

from core.state import BaseState, add


class ManjuState(BaseState, total=False):
    title: str
    style: str
    shots: list
    cursor: int
    image_prompts: list
    video_prompts: list
    images: Annotated[list, add]
    videos: Annotated[list, add]
    audios: Annotated[list, add]
    package: dict
    notes: Annotated[list, add]
