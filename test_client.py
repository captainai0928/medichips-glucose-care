#!/usr/bin/env python3
"""
medichips-glucose-care MCP 서버 테스트 클라이언트.

공식 MCP Python SDK의 streamablehttp_client로 실제 접속해
tools/list 확인 + 5개 검증 케이스를 순서대로 호출한다.

사용법:
    .venv/bin/python server.py &          # 서버 먼저 기동 (기본 8080)
    .venv/bin/python test_client.py       # 접속 테스트
"""

import asyncio
import os
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

PORT = os.environ.get("PORT", "8080")
SERVER_URL = f"http://127.0.0.1:{PORT}/mcp"


def _print_header(title: str) -> None:
    print("\n" + "=" * 70)
    print(title)
    print("=" * 70)


async def main() -> None:
    _print_header(f"접속 대상: {SERVER_URL}")

    async with streamablehttp_client(SERVER_URL) as (read, write, _get_session_id):
        async with ClientSession(read, write) as session:
            await session.initialize()
            print("✅ initialize 핸드셰이크 성공")

            # ── tools/list ──
            _print_header("tools/list")
            tools_result = await session.list_tools()
            tool_names = [t.name for t in tools_result.tools]
            print(f"등록된 도구 수: {len(tool_names)}")
            for t in tools_result.tools:
                print(f"  - {t.name}: {t.description.strip().splitlines()[0]}")

            expected = {"check_glucose", "check_symptom", "analyze_glucose_trend", "make_family_report"}
            missing = expected - set(tool_names)
            if missing:
                print(f"❌ 누락된 도구: {missing}")
                sys.exit(1)
            print("✅ 4개 도구 모두 확인됨")

            # ── 검증 1: check_glucose(45) -> RED 예상 ──
            _print_header("검증 1: check_glucose(value=45) -> RED 예상")
            r1 = await session.call_tool("check_glucose", {"value": 45})
            text1 = r1.content[0].text
            print(text1)
            assert "RED" in text1, "❌ RED 판정이 아님"
            print("✅ RED 확인")

            # ── 검증 2: check_glucose(95, fasting) -> GREEN 예상 ──
            _print_header("검증 2: check_glucose(value=95, context=fasting) -> GREEN 예상")
            r2 = await session.call_tool("check_glucose", {"value": 95, "context": "fasting"})
            text2 = r2.content[0].text
            print(text2)
            assert "GREEN" in text2, "❌ GREEN 판정이 아님"
            print("✅ GREEN 확인")

            # ── 검증 3: check_symptom("가슴이 아프고 숨이 차요") -> RED 예상 ──
            _print_header("검증 3: check_symptom('가슴이 아프고 숨이 차요') -> RED 예상")
            r3 = await session.call_tool("check_symptom", {"description": "가슴이 아프고 숨이 차요"})
            text3 = r3.content[0].text
            print(text3)
            assert "RED" in text3, "❌ RED 판정이 아님"
            print("✅ RED 확인")

            # ── 검증 4: analyze_glucose_trend (3개 수치) ──
            _print_header("검증 4: analyze_glucose_trend (3개 수치)")
            readings = [
                {"value": 95, "context": "fasting"},
                {"value": 210, "context": "postprandial"},
                {"value": 45, "context": "random"},
            ]
            r4 = await session.call_tool("analyze_glucose_trend", {"readings": readings})
            text4 = r4.content[0].text
            print(text4)
            assert "평균" in text4 and "RED" in text4, "❌ 추세 분석 출력 형식 이상"
            print("✅ 추세 분석 확인")

            # ── 검증 5: make_family_report ──
            _print_header("검증 5: make_family_report")
            r5 = await session.call_tool(
                "make_family_report",
                {"readings": readings, "patient_name": "아버지", "note": "다음 진료는 다음 주 화요일입니다"},
            )
            text5 = r5.content[0].text
            print(text5)
            assert "아버지" in text5, "❌ patient_name 반영 안됨"
            print("✅ 가족 리포트 확인")

            _print_header("모든 검증 통과 ✅")


if __name__ == "__main__":
    asyncio.run(main())
