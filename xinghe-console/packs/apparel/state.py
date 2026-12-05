"""服装包状态：字段完全是另一套业务，底座不需要改任何代码。"""
from __future__ import annotations

from typing import Annotated

from core.state import BaseState, add


class ApparelState(BaseState, total=False):
    design: dict
    images: Annotated[list, add]
    spec: dict
