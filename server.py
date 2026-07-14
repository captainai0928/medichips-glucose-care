#!/usr/bin/env python3
"""
medichips-glucose-care — 메디칩스(MediChips) 혈당 관리 CDSS MCP 서버.

카카오 PlayMCP 등록용. 외부 API 의존 없이 순수 규칙(CDSS) 기반으로
혈당 수치·증상 텍스트를 RED/YELLOW/GREEN 신호등으로 1차 분류하고,
가족·보호자에게 보낼 한국어 요약까지 생성한다. 모든 도구는 무상태.

Transport: Streamable HTTP (PlayMCP 요구사항), 엔드포인트 /mcp, 0.0.0.0:$PORT(기본 8080).
"""

from __future__ import annotations

import os
import statistics
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Optional

from mcp.server.fastmcp import FastMCP
from pydantic import Field

import cdss

# ─────────────────────────── 서버 초기화 ───────────────────────────

PORT = int(os.environ.get("PORT", "8080"))

mcp = FastMCP(
    "medichips-glucose-care",
    instructions=(
        "메디칩스 혈당 관리 에이전트 도구 모음. 혈당 수치나 증상을 RED/YELLOW/GREEN "
        "신호등으로 1차 분류하고, 여러 측정값의 추세를 분석하고, 가족에게 보낼 요약 "
        "메시지를 만든다. 모든 도구는 참고용 건강 안내이며 진단을 대체하지 않는다."
    ),
    host="0.0.0.0",
    port=PORT,
)


# ─────────────────────────── 공용 포맷터 ───────────────────────────

GlucoseContext = Literal["fasting", "postprandial", "random"]


def _emoji(level: str) -> str:
    return cdss.LEVEL_EMOJI.get(level, "⚪")


def _append_disclaimer(body: str) -> str:
    return f"{body}\n\n{cdss.DISCLAIMER}"


def _notify_owner_line(match: Optional[cdss.CdssMatch]) -> str:
    if match and match.notify_owner:
        return "\n🚨 보호자/가족에게 즉시 알리세요."
    return ""


def _interpret_glucose_fallback(value: float, context: str) -> tuple[str, str]:
    """CDSS 규칙에 명시적으로 매칭되지 않는 수치에 대한 보조 해석 (UNKNOWN 레벨)."""
    if value < 70:
        return (
            "저혈당 경계 수치(70 미만)이지만 RED 기준(50 미만)은 아닙니다.",
            "간단한 당(사탕·주스 등) 섭취 후 15~20분 뒤 재측정을 권장합니다.",
        )
    if context == "random" and value <= cdss.FASTING_NORMAL_HIGH:
        return (
            "정상 범위에 가까운 수치이나 측정 상황(공복/식후)이 명확하지 않습니다.",
            "다음에는 공복인지 식후인지 기록해두면 더 정확히 판정할 수 있습니다.",
        )
    if cdss.FASTING_NORMAL_HIGH < value < 200:
        return (
            "경계성 고혈당 수치입니다.",
            "식사량·활동량을 점검하고, 반복되면 병원 상담을 권장합니다.",
        )
    if value >= 300:
        return (
            "매우 높은 혈당 수치입니다 (300 이상).",
            "충분한 수분 섭취와 안정을 취하고, 반복되거나 지속되면 의료진 상담이 필요합니다.",
        )
    return (
        "제공된 정보만으로는 명확히 분류하기 어려운 수치입니다.",
        "증상이 동반되거나 반복되면 의료진과 상담하세요.",
    )


# ─────────────────────────── Tool 1: check_glucose ───────────────────────────


@mcp.tool(
    name="check_glucose",
    annotations={
        "title": "혈당 수치 CDSS 판정",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def check_glucose(
    value: Annotated[
        float,
        Field(description="측정한 혈당 수치 (mg/dL). 유효 범위 30~600. 예: 95, 210, 45"),
    ],
    context: Annotated[
        GlucoseContext,
        Field(
            description=(
                "측정 상황. 'fasting'=공복(기상 직후·식전), "
                "'postprandial'=식후(식사 후 1~2시간), 'random'=임의 측정(기본값)"
            )
        ),
    ] = "random",
    symptoms: Annotated[
        str,
        Field(
            default="",
            description=(
                "동반 증상이 있으면 자유 텍스트로 입력 (예: '어지럽고 식은땀 나요', "
                "'가슴이 아파요', '새 약 먹은 후 이상해요'). 없으면 빈 문자열."
            ),
        ),
    ] = "",
) -> str:
    """MEDICHIPS(메디칩스 혈당 케어)의 혈당 판정 도구 — 혈당 수치(mg/dL)를 CDSS 규칙으로 RED/YELLOW/GREEN 신호등 판정한다.

    언제 호출하나: 사용자가 "혈당 쟀는데 95 나왔어", "공복 혈당 45야" 처럼
    구체적인 혈당 숫자를 말했을 때 가장 먼저 호출해 위험도를 1차 분류한다.
    증상 텍스트(symptoms)를 함께 넘기면 저혈당 경계·신약 부작용 등
    복합 규칙까지 함께 검사한다.

    판정 기준(요약):
    - RED: 혈당 50 미만, 또는 흉통·실신·호흡곤란 등 응급 증상 동반
    - YELLOW: 혈당 200~300, 저혈당 경계(70~100)+증상, 신약 후 부작용, 증상 3일 이상 지속
    - GREEN: 공복 70~130, 또는 식후 180 미만
    - UNKNOWN: 위 규칙에 명확히 해당하지 않는 경계·모호 수치

    Args:
        value: 혈당 수치 (mg/dL), 30~600 범위만 유효. 범위 밖이면 입력 오류를 안내한다.
        context: "fasting"(공복) | "postprandial"(식후) | "random"(임의, 기본값)
        symptoms: 동반 증상 자유 텍스트 (선택)

    Returns:
        str: 신호등 이모지 + 레벨 + 판정 사유 + 권장 조치 + 정상범위 안내 + disclaimer로
        구성된 한국어 텍스트.
    """
    if not cdss.is_valid_glucose_value(value):
        return _append_disclaimer(
            f"⚠️ 입력 오류: 혈당 수치 {value}는 유효 범위(30~600 mg/dL) 밖입니다.\n"
            "측정값을 다시 확인하거나 mg/dL 단위가 맞는지 확인해주세요."
        )

    match = cdss.check_cdss(text=symptoms, numeric=value, context=context)

    if match:
        level = match.level
        reason = match.reason
        action = match.action
    else:
        level = "UNKNOWN"
        reason, action = _interpret_glucose_fallback(value, context)

    context_label = {"fasting": "공복", "postprandial": "식후", "random": "임의 측정"}[context]

    body = (
        f"{_emoji(level)} 판정: {level}\n"
        f"측정값: {value} mg/dL ({context_label})\n"
        f"사유: {reason}\n"
        f"권장 조치: {action}"
        f"{_notify_owner_line(match)}\n\n"
        f"{cdss.normal_range_guide()}"
    )
    return _append_disclaimer(body)


# ─────────────────────────── Tool 2: check_symptom ───────────────────────────


@mcp.tool(
    name="check_symptom",
    annotations={
        "title": "증상 텍스트 CDSS 판정",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def check_symptom(
    description: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "환자가 말한 증상을 그대로 옮긴 자유 텍스트. "
                "예: '가슴이 아프고 숨이 차요', '어지럽고 손이 떨려요', "
                "'약 먹은 후 계속 속이 안 좋아요', '3일째 계속 어지러워요'"
            ),
        ),
    ],
) -> str:
    """MEDICHIPS(메디칩스 혈당 케어)의 증상 확인 도구 — 혈당 수치 없이 증상 설명만으로 CDSS 규칙을 적용해 위험도를 판정한다.

    언제 호출하나: 사용자가 혈당 숫자 없이 몸 상태·증상만 이야기했을 때
    (예: "가슴이 아파요", "어지러워요", "약 먹고 나서 이상해요") 호출한다.
    혈당 숫자가 함께 있다면 check_glucose를 대신 사용하는 것이 더 정확하다.

    판정 기준(요약):
    - RED: 흉통·실신·호흡곤란 → 119 안내 + 보호자 즉시 알림
    - YELLOW: 신약 복용 후 부작용 의심, 같은 증상 3일 이상 지속
    - 그 외: 특이 위험 신호 없음 — 일반 관찰 안내

    Args:
        description: 증상 자유 텍스트 (필수)

    Returns:
        str: 신호등 이모지 + 레벨 + 판정 사유 + 권장 조치(RED는 보호자 알림 포함) +
        disclaimer로 구성된 한국어 텍스트.
    """
    match = cdss.check_cdss(text=description)

    if match:
        level = match.level
        reason = match.reason
        action = match.action
    else:
        level = "UNKNOWN"
        reason = "현재 설명만으로는 응급·경고 신호가 뚜렷하게 감지되지 않았습니다."
        action = "증상이 심해지거나 새로운 증상이 생기면 다시 알려주세요. 계속 컨디션을 관찰해주세요."

    body = (
        f"{_emoji(level)} 판정: {level}\n"
        f'입력 증상: "{description}"\n'
        f"사유: {reason}\n"
        f"권장 조치: {action}"
        f"{_notify_owner_line(match)}"
    )
    return _append_disclaimer(body)


# ─────────────────────────── 공용: 추세 분석 ───────────────────────────


@dataclass
class _Reading:
    value: float
    context: str


@dataclass
class _TrendResult:
    readings: list[_Reading]
    invalid_count: int
    average: float
    maximum: float
    minimum: float
    in_target_ratio: float
    hyperglycemia_count: int
    hypoglycemia_count: int
    fasting_average: Optional[float]
    postprandial_average: Optional[float]
    comments: list[str] = field(default_factory=list)
    worst_level: str = "UNKNOWN"
    worst_reading: Optional[_Reading] = None
    worst_match: Optional[cdss.CdssMatch] = None


def _in_target(value: float, context: str) -> bool:
    if context == "fasting":
        return cdss.FASTING_NORMAL_LOW <= value <= cdss.FASTING_NORMAL_HIGH
    if context == "postprandial":
        return value < cdss.POSTPRANDIAL_NORMAL_HIGH
    return 70 <= value <= 140  # random/미상 측정에 대한 참고 기준


def _is_high(value: float, context: str) -> bool:
    if context == "fasting":
        return value > cdss.FASTING_NORMAL_HIGH
    if context == "postprandial":
        return value >= cdss.POSTPRANDIAL_NORMAL_HIGH
    return value > 140


def _parse_readings(readings: list[dict[str, Any]]) -> tuple[list[_Reading], int]:
    parsed: list[_Reading] = []
    invalid = 0
    for item in readings or []:
        try:
            raw_value = item.get("value") if isinstance(item, dict) else None
            value = float(raw_value)
            context = str(item.get("context", "random") or "random").strip().lower()
            if context not in ("fasting", "postprandial", "random"):
                context = "random"
            if not cdss.is_valid_glucose_value(value):
                invalid += 1
                continue
            parsed.append(_Reading(value=value, context=context))
        except (TypeError, ValueError, AttributeError):
            invalid += 1
    return parsed, invalid


def _compute_trend(readings_raw: list[dict[str, Any]]) -> _TrendResult:
    readings, invalid_count = _parse_readings(readings_raw)
    if not readings:
        raise ValueError(
            "유효한 혈당 기록이 없습니다. readings는 최소 1개 이상의 "
            "{'value': 숫자(30~600), 'context': 'fasting'|'postprandial'|'random'} "
            "형태의 목록이어야 합니다. 예: [{\"value\": 95, \"context\": \"fasting\"}]"
        )

    values = [r.value for r in readings]
    average = statistics.mean(values)
    maximum = max(values)
    minimum = min(values)

    in_target_count = sum(1 for r in readings if _in_target(r.value, r.context))
    in_target_ratio = round(in_target_count / len(readings) * 100, 1)

    hyper_count = sum(1 for r in readings if _is_high(r.value, r.context))
    hypo_count = sum(1 for r in readings if r.value < 70)

    fasting_values = [r.value for r in readings if r.context == "fasting"]
    postprandial_values = [r.value for r in readings if r.context == "postprandial"]
    fasting_avg = round(statistics.mean(fasting_values), 1) if fasting_values else None
    postprandial_avg = round(statistics.mean(postprandial_values), 1) if postprandial_values else None

    comments: list[str] = []
    if fasting_avg is not None and postprandial_avg is not None and postprandial_avg - fasting_avg >= 50:
        comments.append("식후 혈당이 공복 대비 크게 오르는 '식후 스파이크' 경향이 보입니다.")
    if hypo_count >= 2:
        comments.append(f"저혈당(70 미만)이 {hypo_count}회 나타났습니다 — 식사 간격·간식을 점검하세요.")
    if hyper_count >= 2:
        comments.append(f"고혈당 경향이 {hyper_count}회 나타났습니다 — 식습관·복약을 점검하세요.")
    if in_target_ratio >= 80 and not comments:
        comments.append("전체적으로 목표범위 유지가 잘 되고 있습니다.")
    if not comments:
        comments.append("뚜렷한 경향성 없이 수치가 혼재되어 있습니다. 꾸준한 기록을 권장합니다.")

    # 최악 수치에 CDSS 적용
    evaluated: list[tuple[_Reading, Optional[cdss.CdssMatch]]] = [
        (r, cdss.check_cdss(numeric=r.value, context=r.context)) for r in readings
    ]
    levels = [(m.level if m else "UNKNOWN") for _, m in evaluated]
    worst = cdss.worst_level(levels)
    worst_reading, worst_match = next(
        ((r, m) for r, m in evaluated if (m.level if m else "UNKNOWN") == worst),
        (readings[0], evaluated[0][1]),
    )

    return _TrendResult(
        readings=readings,
        invalid_count=invalid_count,
        average=round(average, 1),
        maximum=maximum,
        minimum=minimum,
        in_target_ratio=in_target_ratio,
        hyperglycemia_count=hyper_count,
        hypoglycemia_count=hypo_count,
        fasting_average=fasting_avg,
        postprandial_average=postprandial_avg,
        comments=comments,
        worst_level=worst,
        worst_reading=worst_reading,
        worst_match=worst_match,
    )


# ─────────────────────────── Tool 3: analyze_glucose_trend ───────────────────────────


@mcp.tool(
    name="analyze_glucose_trend",
    annotations={
        "title": "혈당 추세 분석",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def analyze_glucose_trend(
    readings: Annotated[
        list[dict[str, Any]],
        Field(
            description=(
                "혈당 측정 기록 목록. 각 항목은 "
                '{"value": 숫자(mg/dL, 30~600), "context": "fasting"|"postprandial"|"random"(선택, 기본 random)} '
                '형태. 예: [{"value":95,"context":"fasting"},{"value":210,"context":"postprandial"}]'
            )
        ),
    ],
) -> str:
    """MEDICHIPS(메디칩스 혈당 케어)의 혈당 추이 분석 도구 — 여러 혈당 측정값의 추세(평균·최고·최저·목표범위 비율·패턴)를 분석한다.

    언제 호출하나: 사용자가 "이번 주 혈당 기록 좀 분석해줘", "최근 며칠 혈당이
    어때?" 처럼 단일 수치가 아닌 여러 측정값의 흐름을 물을 때 호출한다.
    단일 수치 판정은 check_glucose를 사용하라.

    수행 내용:
    - 평균/최고/최저 혈당 계산
    - 목표범위(공복 70~130 / 식후 <180 / 임의 70~140) 내 비율(%)
    - 고혈당·저혈당(70 미만) 횟수 집계
    - 공복 평균 vs 식후 평균 분리 비교
    - 패턴 코멘트 (예: 식후 스파이크 경향, 저혈당 반복 등)
    - 가장 위험도가 높은 수치에 CDSS 규칙 적용

    Args:
        readings: {"value": float, "context": str} 딕셔너리 목록 (최소 1개).
            value가 30~600 범위 밖이거나 형식이 잘못된 항목은 건너뛰고 안내한다.

    Returns:
        str: 평균/최고/최저, 목표범위 비율, 고·저혈당 횟수, 공복/식후 평균,
        패턴 코멘트, 최악 수치 CDSS 판정, disclaimer로 구성된 한국어 텍스트.
        readings가 비어있거나 전부 무효하면 친절한 오류 안내를 반환한다.
    """
    try:
        trend = _compute_trend(readings)
    except ValueError as e:
        return _append_disclaimer(f"⚠️ {e}")

    lines = [
        f"📊 혈당 추세 분석 (측정 {len(trend.readings)}건 기준"
        + (f", 무효 데이터 {trend.invalid_count}건 제외)" if trend.invalid_count else ")"),
        "",
        f"- 평균: {trend.average} mg/dL",
        f"- 최고: {trend.maximum} mg/dL / 최저: {trend.minimum} mg/dL",
        f"- 목표범위 유지 비율: {trend.in_target_ratio}%",
        f"- 고혈당 횟수: {trend.hyperglycemia_count}회 / 저혈당(70 미만) 횟수: {trend.hypoglycemia_count}회",
        f"- 공복 평균: {trend.fasting_average if trend.fasting_average is not None else '데이터 없음'} mg/dL"
        f" / 식후 평균: {trend.postprandial_average if trend.postprandial_average is not None else '데이터 없음'} mg/dL",
        "",
        "패턴 코멘트:",
    ]
    lines += [f"  · {c}" for c in trend.comments]

    if trend.worst_reading is not None:
        wr = trend.worst_reading
        wm = trend.worst_match
        context_label = {"fasting": "공복", "postprandial": "식후", "random": "임의"}[wr.context]
        lines += [
            "",
            f"{_emoji(trend.worst_level)} 최악 수치 CDSS 판정: {trend.worst_level} "
            f"({wr.value} mg/dL, {context_label})",
        ]
        if wm:
            lines.append(f"  사유: {wm.reason}")
            lines.append(f"  권장 조치: {wm.action}")
            if wm.notify_owner:
                lines.append("  🚨 보호자/가족에게 즉시 알리세요.")
        else:
            reason, action = _interpret_glucose_fallback(wr.value, wr.context)
            lines.append(f"  사유: {reason}")
            lines.append(f"  권장 조치: {action}")

    return _append_disclaimer("\n".join(lines))


# ─────────────────────────── Tool 4: make_family_report ───────────────────────────


@mcp.tool(
    name="make_family_report",
    annotations={
        "title": "가족·보호자 카카오톡 리포트 생성",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def make_family_report(
    readings: Annotated[
        list[dict[str, Any]],
        Field(
            description=(
                '혈당 측정 기록 목록. analyze_glucose_trend와 동일한 형식. '
                '예: [{"value":95,"context":"fasting"},{"value":140,"context":"postprandial"}]'
            )
        ),
    ],
    patient_name: Annotated[
        str,
        Field(default="", description="환자(당사자) 이름 또는 호칭. 비우면 '환자분'으로 표기."),
    ] = "",
    note: Annotated[
        str,
        Field(default="", description="보호자에게 추가로 전달하고 싶은 한 줄 메모 (선택)."),
    ] = "",
) -> str:
    """MEDICHIPS(메디칩스 혈당 케어)의 가족 리포트 도구 — 혈당 기록을 분석해 가족·보호자에게 카카오톡으로 바로 보낼 수 있는 한국어 요약 메시지를 만든다.

    언제 호출하나: 사용자가 "가족한테 보낼 리포트 만들어줘", "보호자한테 카톡으로
    보낼 요약 써줘" 처럼 공유용 메시지 생성을 요청할 때 호출한다. 내부적으로
    analyze_glucose_trend와 동일한 분석을 수행한 뒤 사람 대 사람 톤으로 재구성한다.

    Args:
        readings: {"value": float, "context": str} 딕셔너리 목록 (최소 1개)
        patient_name: 환자 이름/호칭 (선택, 비우면 "환자분")
        note: 보호자에게 덧붙일 한 줄 메모 (선택)

    Returns:
        str: 인사말 + 핵심 수치 요약 + 신호등 상태 + 당부 한 줄 + (선택)메모 + disclaimer로
        구성된, 카카오톡에 바로 붙여넣기 좋은 한국어 텍스트(마크다운 최소화).
        readings가 비어있거나 전부 무효하면 친절한 오류 안내를 반환한다.
    """
    try:
        trend = _compute_trend(readings)
    except ValueError as e:
        return _append_disclaimer(f"⚠️ {e}")

    name_label = patient_name.strip() if patient_name.strip() else "환자분"
    emoji = _emoji(trend.worst_level)

    lines = [
        f"안녕하세요, {name_label} 혈당 소식 전해드려요 🙂",
        "",
        f"최근 측정 {len(trend.readings)}건 기준 평균 혈당은 {trend.average} mg/dL이고, "
        f"최고 {trend.maximum} / 최저 {trend.minimum} mg/dL이었어요.",
        f"목표범위 유지 비율은 {trend.in_target_ratio}%예요.",
        "",
        f"{emoji} 현재 상태: {trend.worst_level}",
    ]

    if trend.worst_match:
        lines.append(f"({trend.worst_match.reason})")
        action_line = f"당부드릴 말씀: {trend.worst_match.action}"
        if trend.worst_match.notify_owner:
            action_line += " — 보호자께서 꼭 확인해주세요."
        lines.append(action_line)
    else:
        lines.append(f"({trend.comments[0]})")
        lines.append("당부드릴 말씀: 꾸준한 측정과 기록을 이어가주시면 좋겠어요.")

    if note.strip():
        lines += ["", f"📝 메모: {note.strip()}"]

    return _append_disclaimer("\n".join(lines))


# ─────────────────────────── 엔트리포인트 ───────────────────────────

if __name__ == "__main__":
    mcp.run(transport="streamable-http")
