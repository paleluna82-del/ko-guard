# ko-guard

**English TL;DR:** A single-file Python proxy that keeps local LLM servers from leaking foreign words (English tokens, Cyrillic, CJK) or repetition loops into Korean answers. It watches the streamed reply, and on a leak it cuts the stream, drops the upstream request, and has the model *rewrite* the bad segment via `continue_final_message` at low temperature — no token surgery. Tool calls and reasoning traces pass through untouched. Works with llama-server / radiance; optional hard-block mode needs `suppress_tokens` support and degrades gracefully. Targeted at Radiance serving a quantized Qwen 4.0 35B-A3B (IQ5R) MoE — validated under real agent traffic; other engine/model combinations are untested.

한국어 답에 외국어 단어가 섞이는 현상(유출)과 반복 루프를 되돌리는 **단일 파일 프록시**입니다.

**대상: Radiance(2.6)가 서빙하는 Qwen 4.0 35B-A3B (IQ5R) — 이 엔진+모델 조합 기준으로 집중 검증됨. 다른 엔진/모델 조합은 미검증.**

로컬 LLM(양자화된 MoE 모델 등)이 한국어 문장 중간에 러시아어·영어 단어를 섞거나("저를 **тоже** 경계해야"는 식으로), 루프에 빠지는 문제가 있습니다. ko-guard는 클라이언트와 서버 사이에 서서:

1. 스트리밍되는 **답(content)만** 감시합니다 — 사고(reasoning)·도구 호출(tool_calls)은 그대로 통과
2. 유출/루프가 발견된 시점 직전까지만 내보내고 상류 요청을 끊습니다
3. `[사고 전문 + 지금까지 내보낸 답]`을 assistant로 붙여 `continue_final_message="content"`로 **저온 이어쓰기**를 해 모델이 그 구간을 다시 쓰게 합니다 (토큰을 직접 고치는 방식이 아님)
4. 같은 단어를 정해진 횟수 이상 고집하면 "의도한 용어"로 보고 허용합니다

## 요구 사항

- OpenAI 호환 `/v1/chat/completions` 서버
- **`continue_final_message` 지원** — llama.cpp server·radiance 계열 네이티브. 그 외 백엔드는 미검증
- `/tokenize` (llama-server 호환) — BAN 기능용
- 선택: `suppress_tokens` 필드 지원 엔진(사용자 radiance 로컬 패치 등) — 없으면 BAN만 조용히 무력화, 롤백은 정상 동작
- Python 3 표준 라이브러리만 사용 (의존성 없음)

테스트 환경: radiance 2.6 (AMD ROCm) + Qwen 4.0 35B-A3B IQ5R, 실 에이전트 트래픽.

## 사용법

```bash
# 리슨 포트, 업스트림, 이벤트 로그
python3 ko-guard-proxy.py 8141 http://127.0.0.1:8000 ~/.local/state/ko-guard/events.jsonl
# 클라이언트 base_url을 http://127.0.0.1:8141/v1 으로 바꾸면 끝
```

systemd 유저 서비스 예시는 `examples/ko-guard-proxy.service` 참고.
비스트리밍 요청은 내부적으로 스트리밍으로 받아 한 덩어리로 돌려줍니다.

## 규칙 요약

| 이름 | 판정 | 예 |
|---|---|---|
| E1 | 한글 바로 뒤 붙은 영어 | 을Consumes |
| E2 | 한글+공백(또는 닫는 구두점·괄호 뒤) 소문자 4자+ 단어 | 의 slightly · 완료. streaming |
| E3 | 4자+ 단어가 한글에 바로 붙음 | Such한 |
| E4 | 영어 단어 뒤 말줄임표(자기수정 잔영) | proxy… 아니, |
| cyr | 한글 인접(앞·뒤, 공백 건너뜀) 2자+ 키릴 단어 | 저를 тоже 경계 |
| arab | 2자+ 아랍어 단어(한글 인접 무관) — v2.4 | 부릅니다ودى까지 |
| E5 | 반복 루프 감지 | "다시 다시 다시…" |
| CJK | 괄호 밖 한자·가나·태국 문자 (엔진 필터 없을 때만) | — |

**오탐 방지 제외**: 백틱·코드블록 안, 괄호 인용, 대화 메시지에 이미 나온 단어, 대문자 약어(6자 이하), 코드/코딩 요청, 언어 자체를 묻는 프롬프트(예: "러시아어" 언급 시 cyr, "아랍어" 언급 시 arab 규칙 비활성), 같은 단어 INSIST회 반복 시 허용.

## 되돌림과 재시도 온도

롤백(이어쓰기 재기술)이 발생하면 원인 유형과 같은 위치의 재시도 횟수에 따라 온도를 조절합니다:

- `loop`(E5) 롤백: 항상 **1.0** — 루프 자체가 퇴화 증상이므로 최대 다양성으로 반복 패턴을 끊습니다
- 그 외(외어 유출) 롤백, 같은 절단 위치의 시도 횟수 `n` 기준: **1차(n≤1) 0.3**(`KG_RETRY_TEMP`) → **2차 0.7** → **3차+ 1.0**

근거:
- 유출은 원래 샘플링 조건에서 발생하므로 같은 분포로 재시도하면 재유출 확률이 큽니다. 0.3은 보수적(고확률) 토큰으로 편향시켜 그 자리에서 위험한 외어 토큰이 샘플링에서 이겨 나올 가능성을 크게 줄입니다.
- 0(그리디)을 쓰지 않는 이유: 그리디는 결정적이라 같은 문맥에서 같은 유출을 그대로 재현하고, 저온은 반복·퇴화 텍스트(방지하려는 E5 루프)를 부르기 쉽습니다. 0.3은 "충분히 보수적이면서 탈출할 다양성을 남긴" 값입니다.
- 시도가 늘며 온도를 올리는 이유: 보수적으로 다시 썼는데도 같은 자리에서 또 유출되면 원인이 무작위성이 아니라 문맥 편향(어트랙터)이므로, 다양성을 높여 다른 생성 경로를 택하게 합니다.

## 환경변수

| 변수 | 기본 | 설명 |
|---|---|---|
| `KG_EN` | 1 | 영어 유출 규칙(E1~E4) |
| `KG_EN_PUNCT` | 1 | E2 구두점 다리 — 닫는 괄호·마침표·쉼표 뒤(공백 건너 최대 6자) 영어 유출 탐지 |
| `KG_EN_TOOLS` | 1 | 도구(에이전트) 요청의 prose에도 영어 규칙 적용 |
| `KG_CYR` | 1 | 키릴 유출 규칙(cyr) |
| `KG_ARAB` | 1 | 아랍어 단어 유출 규칙(arab) — 한글 인접 무관, v2.4(12-10) |
| `KG_CJK` | 0 | 한자·가나·태국 차단 — 엔진(lang_guard 등)에 필터가 없을 때만 |
| `KG_LOOP` | 1 | 루프 감지(E5) |
| `KG_INSIST` | 3 | 같은 단어를 이 횟수 이상 고집하면 허용 |
| `KG_BAN` | 1 | 되돌린 단어를 이어쓰기에서 `suppress_tokens`로 차단 (엔진 지원 필요) |
| `KG_PLAN` | 16 | 사고의 외어 계획 신호 판정 글자수 문턱 |
| `KG_RETRY_TEMP` | 0.3 | 이어쓰기 온도 1차 (2차 0.7, 3차+ 1.0 — '되돌림과 재시도 온도' 참고) |
| `KG_MAX_RB` | 12 | 응답당 최대 롤백 횟수 (초과 시 그냥 통과) |

## 검증

모든 롤백은 이벤트 로그(JSONL)에 남습니다:

```json
{"t0": 1796802937.57, "sec": 1.68, "stream": false, "rollbacks": 1,
 "events": [{"pos": 222, "bad": "Привет,", "kind": "cyr", "try": 1}]}
```

`kind` ∈ {`en`, `cyr`, `cjk`, `arab`, `loop`}. 유출 유도 프롬프트로 테스트해 롤백 발생과 최종 텍스트의 클린함을 확인하세요.

## 한계

**실측(2026-12, 실 에이전트 트래픽 75시간)**: 요청 2,387건 중 롤백 발생 63건(2.6%) — 유출 종류 영어 88·루프 12·키릴 1. 대부분은 롤백 1회로 해결(46건), 5회 이상 롤백된 요청은 2건.

**구조적 한계**
- 사후 수습이지 예방이 아니다: 유출이 일어난 뒤 잘하므로 롤백 시 나머지 재디코딩 지연이 발생한다(1회 ≈ 수 초). 한국어 출력 전용이며, 영어 등 기타 언어 가드는 별도 규칙이 필요하다
- 규칙 나열 방식: 나열되지 않은 형태는 그대로 새는다 — 한글 맞춤법 오류, 기술 허용목록 단어(예: `token`), 미등재 문자. 오탐 관리(허용목록·INSIST·예외)가 상시 부담
- 재기술 부작용: 저온 이어쓰기가 치환 오류를 만들 수 있고, 스트리밍 클라이언트에는 잘림·이어쓰기가 보인다
- 문자급 판단이지 시맨틱이 아니다: "이 단어가 문맥에 맞는가"를 모르고 인접성 휴리스틱에 의존 — 예외 분기가 계속 늘어난다
- `continue_final_message` 미지원 백엔드에서는 이어쓰기 단계가 동작하지 않는다
- 근원을 해결하지 않는다: 양자화·샘플링이 유출하는 한 모델 쪽은 그대로이고 모든 소비자가 프록시를 거쳐야 한다

**다른 방식과의 비교**
- logit 억제·문법 제약(GBNF 등): 예방형이라 롤백 지연이 없지만 정당한 영어(제품명·코드)를 오억박할 위험, 엔진 지원 필요, 한·영 혼합 문체의 설계가 복잡하다
- 엔진 내장 필터(lang_guard 등): 생성 옆에서 막혀 지연이 적지만 엔진 종속 — 현 구성과는 계층상 보완 관계
- 파인튜닝/DPO: 유출 빈도를 근본적으로 줄이지만 학습·데이터 비용이 들고 양자화·모델 교체로 재발할 수 있다
- 2단계 검증(언어 식별·소형 모델 재검사): 시맨틱 유출까지 잡지만 지연 추가 또는 모델 추가가 필요하다
- 순수 삭제(재기술 없이 잘라냄): 가장 싸지만 문장이 불결해져 일관성이 떨어진다
- 고비트 양자화·모델 교체: 근원에서 줄이지만 VRAM/속도 비용이 있다

**근본 원인(2026-12 커뮤니티 검증)**: 양자화가 아니다 — BF16·FP8·GGUF 4~8bit, vLLM·SGLang·MLX, 서로 다른 GPU/CPU, 그리디 디코딩까지 같은 비율로 재현되고, 재점수에서 유출 단어가 모델 자기 분포의 2~4위에 오른다(훈련·분포 문제). [QwenLM/Qwen4#15](https://github.com/QwenLM/Qwen4/issues/15)(열림, 12-09 기준 공식 수정 없음)·HF Qwen4-35B-A3B discussion #45 참고.

**커뮤니티 수정**: LPFchan Multilingual-Fix LoRA v3.2(17.7MB, `output.weight`만, Ridge 회귀로 한 번에 계산 — 학습 데이터 불필요, 차용어·코드 보존, PEFT+GGUF) + baguvics trunk adapter v1.0(rank-16, attention·GatedDeltaNet, 자기 유출 쌍 선호학습) 스택 시 langleak-bench 메인셋 유출 **48.7%→3.9%**(컨트롤 185/186). 주의: trunk는 다음 토큰 분포 8.1% 위치에서 변동(지식·수학 미검증, HumanEval+는 차이 없음), 알려진 결함(브랜드명이 답변 문자로 대체, 외국어 코드 요청) 있음. 한글 맞춤법 오류는 수정하지 못함.

**대안 선택 기준**: 양자화 비트는 레버가 아님(배제됨) → 1순위 커뮤니티 LoRA 적용(Radiance 2.6는 `lora:` 설정·요청 `loras`로 PEFT 디렉터리 로드 가능), 2순위 샘플링 프리셋 A/B(모델 카드 프리셋 기준 벤치; temp 1.0/top_p 0.95 고온대는 유출이 더 많다는 보고), 공식 수정은 #15 관망.

## 라이선스

MIT — `LICENSE` 참고.
