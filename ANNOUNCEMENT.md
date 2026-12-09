# ko-guard 공개 소개글 (announcement)

> 공개용 게시물 초안 — 영문(r/LocalLLaMA용) + 국문(한국 개발자 커뮤니티용). 사실 출처: README.md.

# Preventing Foreign-Language Leaks in Korean Output for Radiance + Qwen 4.0 35B-A3B IQ5R (ko-guard)

I'm sharing **ko-guard** (https://github.com/paleluna82-del/ko-guard), a single-file Python proxy with zero external dependencies (Python 3 standard library only) that catches and rolls back foreign-language leaks and repetition loops in Korean LLM responses. It was tested and validated specifically on **Qwen 4.0 35B-A3B IQ5R served via Radiance** (2.6 on AMD ROCm) under real agent traffic. Other engine and model combinations are untested, as the rewrite mechanism relies on native `continue_final_message` support.

Local quantized MoE models occasionally slip foreign tokens—like Cyrillic words (`저를 тоже 경계`), stray English tokens fused with Korean particles (`을Consumes`, `Such한`), or repetition loops—right into the middle of Korean sentences. Instead of doing token surgery, `ko-guard` sits between your OpenAI-compatible client and `/v1/chat/completions` server, monitoring only the streamed `content` field:

- **Reasoning and tool calls pass through untouched:** `reasoning_content` and `tool_calls` are forwarded as-is without interference. Non-streaming requests are streamed internally and returned as a single response.
- **Cut and rewrite on leak:** When a rule triggers, `ko-guard` emits everything up to the bad segment, drops the upstream request, and sends `[full reasoning + emitted content]` back as an assistant message using `continue_final_message="content"` at a low temperature (`KG_RETRY_TEMP`, default `0.3`, dropping to `0` on repeated hits at the same position), for up to `KG_MAX_RB` (default `12`) rollbacks per response.
- **Optional token ban:** If your backend supports `/tokenize` and `suppress_tokens` (e.g., via a local Radiance patch), `ko-guard` can ban the rolled-back word during the rewrite; otherwise, it degrades gracefully and rollbacks still work.

Detection rules cover English leaks (`E1`–`E4`), Cyrillic words of 2+ characters adjacent to Hangul (`cyr`), repetition loops (`E5`), and optionally CJK/Thai characters outside parentheses (`KG_CJK=1` when the engine lacks a built-in filter). To avoid false positives, it skips code blocks and backticks, parenthesized quotes, words already present in the conversation, uppercase acronyms of 6 characters or fewer, coding prompts, and language-specific questions (for instance, mentioning Russian disables `cyr`). If the model insists on the same word `KG_INSIST` times (default `3`), it lets it through.

In testing on Radiance + Qwen 4.0 35B-A3B IQ5R:
- An intentional Cyrillic-leak prompt triggered **1 rollback** and finished with a clean Korean response.
- Normal Korean traffic completed with **0 rollbacks**.
- Tool calls and reasoning traces passed through cleanly.

Since it rewrites rather than editing tokens directly, each rollback adds a few seconds of latency, and it is strictly a Korean-output filter. Setup is just running `ko-guard-proxy.py` and pointing your client's `base_url` to the proxy.

Repository (MIT License): https://github.com/paleluna82-del/ko-guard

---

# Radiance용 Qwen 4.0 35B-A3B IQ5R 한국어 외국어 혼입 방지 프록시 (ko-guard)

로컬 LLM으로 한국어 응답을 생성할 때 문장 중간에 외국어 단어나 반복 루프가 섞이는 현상을 감지해 되돌리는 단일 파일 Python 프록시 **ko-guard**(https://github.com/paleluna82-del/ko-guard)를 공개합니다. 이 도구는 **Radiance(2.6, AMD ROCm)가 서빙하는 Qwen 4.0 35B-A3B IQ5R 조합을 기준으로 집중 검증**되었으며, 다른 엔진이나 모델 조합에서는 아직 검증되지 않았습니다.

양자화된 MoE 모델 등을 로컬에서 구동하다 보면 한국어 문장 안에 키릴 문자(`저를 тоже 경계`)나 엉뚱한 영어 토큰(`을Consumes`, `Such한`), 혹은 같은 표현이 이어지는 반복 루프가 끼어들곤 합니다. `ko-guard`는 Python 3 표준 라이브러리만으로 작성되어 별도 의존성이 없으며, OpenAI 호환 클라이언트와 `/v1/chat/completions` 서버 사이에 위치해 다음과 같이 동작합니다.

- **사고·도구 호출은 그대로 통과:** 스트리밍되는 응답(`content`)만 감시하며, `reasoning_content`와 `tool_calls`는 건드리지 않고 그대로 통과시킵니다. 비스트리밍 요청도 내부적으로는 스트리밍으로 받아 하나의 응답으로 반환합니다.
- **유출 감지 시 재작성(롤백):** 유출이나 루프가 감지되면 문제 구간 직전까지만 내보내고 업스트림 요청을 끊은 뒤, `[사고 전문 + 지금까지 출력한 응답]`을 assistant 메시지로 붙여 `continue_final_message="content"` 기반의 저온 이어쓰기(`KG_RETRY_TEMP` 기본 `0.3`, 같은 위치에서 반복 시 `0`)로 해당 구간을 다시 생성하게 합니다. 토큰을 직접 수정하는 방식이 아니며, 응답당 최대 `KG_MAX_RB`(기본 `12`)회까지 동작합니다.
- **선택적 토큰 차단:** 업스트림 엔진이 `/tokenize`와 `suppress_tokens`를 지원하면(예: Radiance 로컬 패치) 되돌린 단어를 이어쓰기 과정에서 차단할 수 있습니다. 미지원 엔진에서는 해당 기능만 조용히 비활성화되며, 롤백은 정상적으로 동작합니다.

감지 규칙은 영어 유출(`E1`~`E4`), 한글과 인접한 2자 이상 키릴 단어(`cyr`), 반복 루프(`E5`), 그리고 엔진 자체 필터가 없을 때 사용하는 괄호 밖 한자·가나·태국 문자 차단(`KG_CJK`)으로 구성됩니다. 오탐을 줄이기 위해 백틱 및 코드 블록 내부, 괄호 인용, 대화에 이미 등장한 단어, 6자 이하 대문자 약어, 코딩 요청, 언어 자체를 묻는 프롬프트(예: 러시아어 질문 시 `cyr` 비활성화)는 예외로 처리하며, 같은 단어를 `KG_INSIST`(기본 `3`)회 이상 고집하면 의도한 표현으로 판단해 허용합니다.

실제 에이전트 트래픽 기반 검증 결과는 다음과 같습니다.
- 의도적인 키릴 문자 유출 유도 프롬프트에서는 **롤백 1회 후 깔끔하게 완결**되었습니다.
- 정상 한국어 트래픽은 **롤백 0회**로 통과했습니다.
- 도구 호출(`tool_calls`)과 추론(`reasoning`) 출력도 문제없이 그대로 통과했습니다.

토큰 편집 대신 재작성을 수행하므로 롤백 1회당 수 초의 레이턴시가 발생하며, 한국어 출력 전용 필터라는 한계가 있습니다. 프록시를 실행한 뒤 클라이언트의 `base_url`만 프록시 주소로 변경하면 바로 사용할 수 있습니다.

저장소(MIT 라이선스): https://github.com/paleluna82-del/ko-guard
