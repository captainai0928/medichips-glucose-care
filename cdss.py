"""
CDSS (Clinical Decision Support System) — RED/YELLOW/GREEN 1차 분류.

메디칩스(MediChips) TypeScript 원본 규칙(cdss-source.ts)을 Python으로 이식.
규칙 로직·한국어 문구는 원본을 그대로 따르되, 무상태 함수형 Python 관용구로 재구성했다.

우선순위: RED → YELLOW → GREEN 순서로 규칙을 선형 탐색해 첫 매칭을 채택한다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional

# ─────────────────────────── 상수 ───────────────────────────

GLUCOSE_MIN_VALID = 30
GLUCOSE_MAX_VALID = 600

FASTING_NORMAL_LOW = 70
FASTING_NORMAL_HIGH = 130
POSTPRANDIAL_NORMAL_HIGH = 180

LEVEL_EMOJI = {
    "RED": "🔴",
    "YELLOW": "🟡",
    "GREEN": "🟢",
    "UNKNOWN": "⚪",
}

DISCLAIMER = (
    "⚠️ 본 정보는 참고용 건강 안내이며 의료 전문가의 진단·처방을 대체하지 않습니다. "
    "응급 상황에서는 119에 연락하세요."
)


@dataclass
class CdssInput:
    """CDSS 규칙 매칭용 입력 — 원본 TS의 {text, numeric, context}에 대응."""

    text: str = ""
    numeric: Optional[float] = None
    context: Optional[str] = None


@dataclass
class CdssMatch:
    level: str  # "RED" | "YELLOW" | "GREEN"
    rule_id: str
    reason: str
    action: str
    notify_owner: bool = False


@dataclass
class CdssRule:
    id: str
    level: str
    match: Callable[[CdssInput], bool]
    reason: str
    action: str
    notify_owner: bool = False


def _has_severe_symptom(text: str) -> bool:
    return bool(re.search(r"가슴\s*통증|흉통|실신|쓰러|호흡\s*곤란|숨이\s*차", text, re.IGNORECASE))


def _has_new_med_context(text: str) -> bool:
    return bool(re.search(r"약\s*먹은\s*후|약\s*시작|복용\s*후|새\s*약", text, re.IGNORECASE))


def _has_side_effect_words(text: str) -> bool:
    return bool(re.search(r"부작용|이상|불편|이상해", text, re.IGNORECASE))


def _has_low_glucose_symptom_words(text: str) -> bool:
    return bool(re.search(r"어지|땀|배고|어지러|손\s*떨", text, re.IGNORECASE))


def _has_3day_duration_words(text: str) -> bool:
    return bool(re.search(r"3일|사흘|며칠째|계속|지속", text))


def _has_symptom_words(text: str) -> bool:
    return bool(re.search(r"증상|아프|불편", text))


RULES: list[CdssRule] = [
    # ═══════ RED ═══════
    CdssRule(
        id="low-glucose-under-50",
        level="RED",
        match=lambda i: i.numeric is not None and 0 < i.numeric < 50,
        reason="혈당 50 미만 — 매우 위험한 저혈당",
        action="즉시 단 것을 섭취하고 119를 부르세요",
        notify_owner=True,
    ),
    CdssRule(
        id="severe-symptoms",
        level="RED",
        match=lambda i: _has_severe_symptom(i.text),
        reason="응급 의심 증상 (가슴 통증·실신·호흡 곤란)",
        action="즉시 주변에 도움을 요청하고 119에 연락하세요",
        notify_owner=True,
    ),
    # ═══════ YELLOW ═══════
    CdssRule(
        id="new-med-side-effects-14d",
        level="YELLOW",
        match=lambda i: _has_new_med_context(i.text) and _has_side_effect_words(i.text),
        reason="신약 시작 14일 윈도우 내 증상 호소",
        action="약물 부작용 가능성 — SOAP 분석 진행 후 의사 상담 권유",
    ),
    CdssRule(
        id="glucose-high-200-300",
        level="YELLOW",
        match=lambda i: i.numeric is not None and 200 <= i.numeric <= 300,
        reason="혈당 200~300 (반복 시 고혈당 의심)",
        action="식사·약물 점검 + 의사 상담 권유",
    ),
    CdssRule(
        id="glucose-low-70-100-with-symptoms",
        level="YELLOW",
        match=lambda i: (
            i.numeric is not None
            and 70 <= i.numeric < 100
            and _has_low_glucose_symptom_words(i.text)
        ),
        reason="저혈당 경계 (70~100) + 증상",
        action="저혈당 경향 — 식사·간식 점검",
    ),
    CdssRule(
        id="symptom-3days-continuous",
        level="YELLOW",
        match=lambda i: _has_3day_duration_words(i.text) and _has_symptom_words(i.text),
        reason="같은 증상 3일+ 지속",
        action="지속 증상 — 의사 상담 권유",
    ),
    # ═══════ GREEN ═══════
    CdssRule(
        id="fasting-normal",
        level="GREEN",
        match=lambda i: (
            i.numeric is not None
            and FASTING_NORMAL_LOW <= i.numeric <= FASTING_NORMAL_HIGH
            and i.context == "fasting"
        ),
        reason="공복 혈당 정상 (70~130)",
        action="잘 유지 — 칭찬 + 다음 측정 안내",
    ),
    CdssRule(
        id="postprandial-normal",
        level="GREEN",
        match=lambda i: (
            i.numeric is not None
            and i.numeric < POSTPRANDIAL_NORMAL_HIGH
            and i.context == "postprandial"
        ),
        reason="식후 혈당 정상 (<180)",
        action="잘 유지 — 식단 패턴 칭찬",
    ),
]


def check_cdss(text: str = "", numeric: Optional[float] = None, context: Optional[str] = None) -> Optional[CdssMatch]:
    """CDSS pre-check — RULES는 RED → YELLOW → GREEN 순서라 선형 탐색이 우선순위 역할을 한다."""
    cdss_input = CdssInput(text=text or "", numeric=numeric, context=context)
    for rule in RULES:
        if rule.match(cdss_input):
            return CdssMatch(
                level=rule.level,
                rule_id=rule.id,
                reason=rule.reason,
                action=rule.action,
                notify_owner=rule.notify_owner,
            )
    return None


def normal_range_guide() -> str:
    return f"정상범위 안내: 공복 {FASTING_NORMAL_LOW}~{FASTING_NORMAL_HIGH} mg/dL · 식후 <{POSTPRANDIAL_NORMAL_HIGH} mg/dL"


def is_valid_glucose_value(value: float) -> bool:
    return GLUCOSE_MIN_VALID <= value <= GLUCOSE_MAX_VALID


def worst_level(levels: list[str]) -> str:
    """여러 신호등 레벨 중 가장 심각한 것을 반환 (RED > YELLOW > GREEN > UNKNOWN)."""
    priority = {"RED": 3, "YELLOW": 2, "GREEN": 1, "UNKNOWN": 0}
    return max(levels, key=lambda lv: priority.get(lv, 0)) if levels else "UNKNOWN"
