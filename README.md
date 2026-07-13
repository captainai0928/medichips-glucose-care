# medichips-glucose-care — 카카오 PlayMCP 제출용 MCP 서버

메디칩스(MediChips) 혈당 관리 CDSS(임상 의사결정 지원) 규칙을 이식한 Python MCP 서버.
원본 TypeScript 규칙(`cdss-source.ts`)의 RED/YELLOW/GREEN 신호등 로직과 한국어 문구를
그대로 유지하며, 외부 API 의존 없이 순수 규칙 엔진만으로 무상태 동작한다.

## 개요

- 서버 이름: `medichips-glucose-care`
- Transport: **Streamable HTTP** (PlayMCP 요구사항) — 엔드포인트 `/mcp`
- 바인드: `0.0.0.0`, 포트: 환경변수 `PORT` (기본값 `8080`)
- 외부 API 호출 없음, DB 없음, 완전 무상태 — 매 요청 순수 함수로만 판정

## 도구 4종

| 도구 | 설명 | 핵심 입력 |
|---|---|---|
| `check_glucose` | 혈당 수치(mg/dL) + 측정 상황(공복/식후/임의) + 증상 텍스트를 CDSS 규칙으로 RED/YELLOW/GREEN/UNKNOWN 신호등 판정 | `value: float`, `context: "fasting"\|"postprandial"\|"random"`, `symptoms: str` |
| `check_symptom` | 혈당 숫자 없이 증상 설명만으로 응급도(흉통·실신·호흡곤란→RED, 신약 부작용·3일 지속→YELLOW) 판정 | `description: str` |
| `analyze_glucose_trend` | 여러 측정값의 평균/최고/최저/목표범위 비율/공복·식후 평균/패턴 코멘트 + 최악 수치 CDSS 판정 | `readings: list[{"value": float, "context": str}]` |
| `make_family_report` | 위 분석을 카카오톡으로 바로 보낼 수 있는 한국어 가족·보호자 요약 메시지로 재구성 | `readings`, `patient_name`, `note` |

모든 도구는 응답 마지막에 고정 disclaimer를 포함한다:

> ⚠️ 본 정보는 참고용 건강 안내이며 의료 전문가의 진단·처방을 대체하지 않습니다. 응급 상황에서는 119에 연락하세요.

CDSS 규칙 요약 (원본 `cdss-source.ts`와 동일):

- **RED**: 혈당 50 미만 / 흉통·실신·호흡곤란 등 응급 증상 → 119 안내 + 보호자 즉시 알림
- **YELLOW**: 혈당 200~300 / 저혈당 경계(70~100)+증상 / 신약 복용 후 부작용 / 증상 3일 이상 지속
- **GREEN**: 공복 70~130 / 식후 180 미만
- **UNKNOWN**: 위 규칙에 명확히 해당하지 않는 경계·모호 수치 (보조 해석 코멘트 제공)

## 파일 구성

```
cdss.py         # CDSS 규칙 엔진 (RED/YELLOW/GREEN 매칭 로직)
server.py       # FastMCP 서버 + 4개 도구 정의 + 엔트리포인트
requirements.txt
Dockerfile
test_client.py  # 공식 MCP Python SDK 클라이언트로 실제 접속 검증
```

## 로컬 실행법

```bash
cd Projects/medichips-playmcp
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 서버 기동 (기본 포트 8080. 다른 프로세스가 8080을 쓰고 있으면 PORT로 변경)
.venv/bin/python server.py
# 또는: PORT=8091 .venv/bin/python server.py
```

핸드셰이크 curl 확인:

```bash
curl -i -X POST http://127.0.0.1:8080/mcp \
  -H "Accept: application/json, text/event-stream" \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl-test","version":"1.0"}}}'
```

전체 도구 검증 (tools/list + 4개 도구 실제 호출):

```bash
.venv/bin/python test_client.py
```

## Docker 실행법

```bash
docker build -t medichips-glucose-care .
docker run --rm -p 8080:8080 -e PORT=8080 medichips-glucose-care
```

비루트 유저(`appuser`)로 실행되며, `python:3.12-slim` 베이스 + 고정 버전 `requirements.txt`.

## PlayMCP 등록 시 endpoint 형식

카카오클라우드(또는 도메인이 붙은 배포 대상)에 올린 뒤, PlayMCP 등록 화면에는 다음 형식으로 입력한다:

```
https://<도메인>/mcp
```

- PlayMCP는 **Streamable HTTP 전송만 지원**한다 — IP 직접 접속이 아닌 **도메인 필수**.
- 로컬 검증에 쓴 포트(8080/PORT)는 배포 환경에 맞게 리버스 프록시/포트포워딩으로 443 → 내부 포트에 연결한다.

## 참고

- 등록 문안·제출 체크리스트는 같은 디렉토리의 `REGISTRATION.md`, `JAMES-CHECKLIST.md` 참고 (별도 트랙에서 작성됨).
- 원본 TypeScript 규칙: `cdss-source.ts` (본 서버는 이 파일의 규칙·문구를 1:1로 이식).
