#!/usr/bin/env python3
"""한국어 답 외국어 섞임 되돌림 프록시 v2(2026-12-05, v1=ko_guard_proxy.py): ko_guard_proxy2.py LISTEN_PORT UPSTREAM [LOG.jsonl]
v2: 엔진(lang_guard)이 한자·가나·키릴을 막는 뒤에서 영어 쓰레기 단어를 되돌린다(en_bad). 단어가 끝난 뒤 판정.
  E1 한글 바로 뒤 붙은 영어(을Consumes) / E2 한글+공백 뒤 소문자 4자+ 단어(의 slightly) / E3 4자+ 단어가 한글에 바로 붙음(대소문자 무관, Such한·Similar하) / E4 영어 단어 뒤 말줄임표(자기수정 잔영, quebrada… 아니,)
  v2.3(12-09): E2 구두점 다리 — 닫는 괄호·마침표·쉼표 뒤(공백 건너 최대 6자) 한자 맥락의 소문자 영어 유출도 탐지(KG_EN_PUNCT=0으로 끔).
  v2.4(12-10): arab 규칙 — 한글 인접 무관 2자+ 아랍어 단어 유출 탐지(kind=arab). 12-10 사고: 한국어 답에 아랍어 문자 혼입(기존 BAD 정규식에 아랍어권 없음). 아랍어 질문·코드 요청엔 꺼짐(KG_ARAB=0).
  v2.9c(12-10): 마스킹 잔여물 정리 — `****`(볼드 마커만 남은 자국) 접기, 마커·구두점만 남은 응답은 안내 문구로 대체.
  v2.9(12-10): (1) fenced block exemption is per line — only code-like lines are exempt, so wrapping prose in a fence is no longer a bypass (mask and detection share this test) (2) KG_FIM=1 lets /v1/completions through unfiltered for FIM clients (default 403).
  v2.8b(12-10): 빈 답 안내 조건에 되돌림(rb>0) 포함 — 마스킹이 아니라 재시도로 답이 비어도 안내.
  v2.8(12-10): (1) rollback budget is per kind (cjk/en/cyr/arab no longer starve each other), masking also fires when one kind is exhausted (2) CJK punctuation (U+3000-303F, ・, halfwidth punct) stripped by the masker; ideographic space becomes a normal space (3) when masking leaves nothing, emit a short Korean notice instead of an empty answer.
  v2.7(12-10): Claude review fixes — (1) mask is char-level, kind-independent, full range + NFKC (arabic/cyrillic included) (2) only user messages feed allow; char-level allow is hanja/kana only (3) mask also at stream end and before tool_calls (last-word gap) (4) content+reasoning delta: content is still filtered (5) empty masked piece no longer drops tool_calls/finish (6) cyr/arb paren depth double-count + newline reset (7) range gaps (halfwidth kana, Ext B, kangxi radicals, cyrillic supplement, arabic presentation forms) (8) code request no longer disables cyr/arb prose checks (9) other generation endpoints 403.
  v2.6(12-10): 재시도 소진 시 fail-open 수정 — 12회 되돌림 후 금지 문자를 그대로 통과시키던 구멍. 이제 CJK 마스킹(코드스팬·대화단어 예외) + 아랍어 문자 제거. 한자·가나도 대화에 이미 나온 글자는 허용(엔진 lg_user_scripts와 정합) — 盲者 인용 12연타 낭비 제거.
  v2.5(12-10): 괄호 조밀화 — 한자·가나는 괄호 안이라도 금지(괄호 스킵 제거). 12-10 스캔 실측: (国产)류 괄호 혼입이 스킵을 타고 통과. 키릴·태국은 괄호 스킵 유지(cyr_bad 인접 판독이 전담).
  제외: 백틱 안, 대문자 약어 6자 이하, 대화 메시지에 나온 단어, 기술 허용 목록. 도구(에이전트) 요청도 prose는 영어 필터(E1~E3)·도구 호출은 통과(KG_EN_TOOLS=0이면 도구 요청 제외). '영어/English' 언급 시 영어 규칙 끔.
v2.2(12-09): cyr 규칙 — 한글과 인접(앞·뒤, 공백 건너뜀)한 2자+ 키릴 단어를 유출로 보고 되돌림. 제외: 코드블록·백틱, 괄호 인용, 대화 메시지에 나온 단어, INSIST번 고집, 코드·코딩 요청, 러시아어/키릴 질문. 도구 호출·reasoning은 계속 그대로 통과(KG_CYR=0이면 끔).
- 사고(reasoning_content)·도구 호출은 그대로 통과.
- 답(content)에 괄호 밖 한자·가나·키릴·태국 문자가 나오면 그 직전까지만 내보내고 상류 요청을 끊은 뒤,
  [사고 전문 + 지금까지 내보낸 답]을 assistant 메시지로 붙여 continue_final_message="content" 로 이어 쓰게 한다(온도 낮춤).
- 재시도 온도 스케줄: 같은 위치 1차 0.3(KG_RETRY_TEMP) → 2차 0.7 → 3차+ 1.0; 루프(E5) 롤백은 항상 1.0. 되돌림은 응답당 최대 MAX_RB 회(넘으면 그대로 통과).
- 비스트리밍 요청은 안에서 스트리밍으로 받아 한 덩어리로 돌려준다.
환경변수: KG_RETRY_TEMP(기본 0.3), KG_MAX_RB(기본 12)."""
import http.server, json, os, re, sys, threading, time, unicodedata, urllib.request, urllib.error
PORT, UP = int(sys.argv[1]), sys.argv[2].rstrip("/")
LOG = sys.argv[3] if len(sys.argv) > 3 else None
RETRY_TEMP, MAX_RB = float(os.environ.get("KG_RETRY_TEMP", "0.3")), int(os.environ.get("KG_MAX_RB", "12"))
EN_ON = os.environ.get("KG_EN", "1") != "0"
EN_PUNCT = os.environ.get("KG_EN_PUNCT", "1") != "0"   # v2.3: E2 구두점 다리 — 닫는 괄호·마침표 뒤 소문자 영어 유출도 탐지
EN_TOOLS = os.environ.get("KG_EN_TOOLS", "1") != "0"   # 도구(에이전트) 요청도 prose 영어 필터 적용: 기본 켬. 0이면 예전처럼 도구 요청은 영어 필터 제외
INSIST = int(os.environ.get("KG_INSIST", "3"))
CJK = os.environ.get("KG_CJK", "0") != "0"   # 엔진 필터 없이 쓸 때만 1
KANA_RE = re.compile("[\u3040-\u30ff]"); CYR_RE = re.compile("[\u0400-\u04ff]")
CYRW = re.compile("[\u0400-\u052f]{2,}")   # v2.2: 키릴 단어(2자+) — 한글 인접 시 유출로 판정
RU_ASK = re.compile(r"러시아어|키릴|Cyrillic|cyrillic|русск", re.I)   # 러시아어 질문엔 cyr 규칙 끔
CYR_ON = os.environ.get("KG_CYR", "1") != "0"
ARW = re.compile("[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufeff]{2,}")   # v2.4: 아랍어 단어(2자+)
AR_ASK = re.compile(r"아랍어|아랍 문자|Arabic|arabic|عرب", re.I)   # v2.4: 아랍어 질문엔 arab 규칙 끔
ARB_ON = os.environ.get("KG_ARAB", "1") != "0"
PLAN_N = int(os.environ.get("KG_PLAN", "16"))   # 글자 수(엔진은 토큰 8개) — 12-05 f2: 키릴 단어 하나(8자)로 필터 전체가 꺼져 이곳에서 누수
BAN = os.environ.get("KG_BAN", "1") != "0"   # v3(12-05 02:25): 되돌린 영어 단어를 이어쓰기에서 suppress_tokens 로 막음(Radiance 로컬 패치 v7 필요)
BAD = re.compile("[\u3005\u3007\u2e80-\u2eff\u2f00-\u2fdf\u3100-\u312f\u3190-\u319f\u3200-\u33ff\uff66-\uff9d\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u0400-\u052f\u2de0-\u2dff\ua640-\ua69f\u0e00-\u0e7f\U00020000-\U0003ffff\U0002f800-\U0002fa1f]")   # v2.7
SEP = " \t\n\u00a0\u200b\u200c\u200d.,!?:;\"'"   # v2.7: separators for cyrillic adjacency (NBSP/ZWSP/punct)
MASKP = re.compile("[\u3000-\u303f\u30fb\uff61-\uff65]")   # v2.8: CJK 문장부호(。、「」 등) — 탐지가 아니라 마스킹 단계에서 제거
RESIDUE = re.compile("[`*_~>#\\-\\s.,!?:;'\"()\\[\\]{}<>|/\\\\+=\\u200b\\u200c\\u200d]")   # v2.9c: 마커/구두점만 남았는지 판정
MASK_ON = os.environ.get("KG_MASK", "1") != "0"   # v2.6: 재시도 소진 후 금지문자 마스킹(끄면 구 동작=통과)
CJKP = re.compile("[\u3005\u3007\u2e80-\u2eff\u2f00-\u2fdf\u3100-\u312f\u3190-\u319f\u3200-\u33ff\uff66-\uff9d\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff\U0002f800-\U0002fa1f]")   # v2.7: banned even inside parentheses
ARALL = re.compile("[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufeff]")   # v2.7


def is_bad_char(ch):
    """v2.7: banned-char test — BAD (han/kana/cyr/thai/ext) + all arabic + compat/astral."""
    if BAD.match(ch) or ARALL.match(ch):
        return True
    o = ord(ch)
    return 0xf900 <= o <= 0xfaff or 0x20000 <= o <= 0x3ffff or 0x2f800 <= o <= 0x2fa1f


def mask_bad(sent, piece, skip):
    """v2.7: last line of defence — remove banned chars one by one (NFKC catches halfwidth/compat forms).
    Inside a code span a char survives only if the conversation already used it (skip)."""
    full = sent + piece
    base = len(sent)
    out = []
    removed = False
    for i in range(base, len(full)):
        ch = full[i]
        if ch in skip:
            out.append(ch)
            continue
        if MASKP.match(ch):                      # v2.8: CJK 문장부호 제거(전각 공백은 일반 공백으로)
            out.append(" " if ch == "\u3000" else "")
            removed = True
            continue
        nf = unicodedata.normalize("NFKC", ch)
        bad = is_bad_char(ch) or (nf != ch and any(is_bad_char(c) for c in nf))
        if bad and not in_code_fence_line(full, i):   # v2.9: 펜스 안 코드 줄만 보존(산문 펜스·인라인 백틱은 제거)
            removed = True
            continue
        out.append(ch)
    r = "".join(out)
    if removed:
        r = re.sub(r"\*{4,}", "", r)                 # v2.9c: **中** → **** 자국 제거
    return r


lock = threading.Lock()
LOOP_RE = re.compile(r"([ -~]{2,10})\1{4,}")   # E5: ASCII 단위 5+연속 반복 + 이력 2+회 → 루프 절단
LOOP_ON = os.environ.get("KG_LOOP", "1") != "0"


def first_bad(sent, piece, skip=frozenset()):
    """piece 안에서 금지 문자의 첫 위치(없으면 -1). 괄호 깊이는 sent 부터 이어서 센다.
    v2.5: 한자·가나는 괄호 안이라도 금지 — 12-10 스캔에서 (国产)류 괄호 혼입이 스킵을 타고 통과 확인.
    키릴·태국은 괄호 스킵 유지(인접 판정 전담 규칙 존재)."""
    depth = 0
    for ch in sent:                      # v2.7: newline resets the paren depth (unclosed "(" must not exempt the rest)
        if ch in "(（": depth += 1
        elif ch in ")）": depth = max(0, depth - 1)
        elif ch == "\n": depth = 0
    for i, ch in enumerate(piece):
        if ch in "(（": depth += 1
        elif ch in ")）": depth = max(0, depth - 1)
        elif ch == "\n": depth = 0
        elif BAD.match(ch) and (depth == 0 or CJKP.match(ch)) and ch not in skip: return i
    return -1


HANGUL = lambda c: "\uac00" <= c <= "\ud7a3"
LATW = re.compile(r"[A-Za-z]+")
TECH = set("""python numpy pandas docker git github linux list tuple dict set json http https api sql html css java javascript
typescript rust golang react node npm pip conda venv bash shell yaml toml regex null none true false self def class import
print return lambda async await main index tree hash cache cloud token tokens prompt model loss batch epoch tensor
ml kg mm cm km tsp tbsp ms gb mb kb tb ghz mhz kcal mg ppm etc vs ok frozenset etcd merge rebase feature branch commit push pull clone stash diff patch podman systemd journalctl rocm cuda vram ram gpu ssd llm tp gguf int8 int4 fp16 bf16 prefill decode lora moe mtp kv sdk cli ssh tls ssl grpc graphql redis kafka postgres sqlite mysql nginx fastapi flask django pytorch torch pytest cmake ninja tailscale wireguard nvme pcie rdna vllm sglang llama strata radiance qwen claude gemini openai hermes opencode openwebui comfyui dhcp vlan tcp udp dns cdn jwt oauth cors crud rest svg png jpg webp mp4 wav utf ascii cron chmod chown sudo grep awk sed curl wget rsync tar gzip zstd zip sha md5 aes rsa hmac uuid enum struct yield const static void bool char byte float double string array vector slice stack queue heap graph node edge leaf root trie lru fifo lifo lock mutex atomic thread daemon socket pipe fork exec mmap ioctl epoll uring kernel driver bios uefi acpi numa simd avx tflops tops tps ttft pps gc oom deadlock webhook endpoint payload header cookie session proxy gateway router bridge firewall sandbox container image volume mount symlink inode journal snapshot backup rollback deploy staging prod lint build test bench eval stream chunk context window prefix suffix embed embedding logit logits softmax argmax greedy sampler sampling draft verify spec attention transformer encoder decoder tokenizer vocab checkpoint safetensors onnx triton flash paged sparse dense linear norm rope swiglu silu gelu relu bias weight weights rank shard peer allreduce ring host device pinned mapped arena slab pool slot slots block blocks page pages tier disk swap memlock ulimit cgroup namespace pod helm kube kubectl terraform ansible prometheus grafana webpack vite eslint prettier babel nextjs svelte vue angular tailwind prisma oauth2 openid saml ldap kerberos pkcs x509""".split())
EN_ASK = re.compile(
    r"영어|영문|English|english|철자|스펠링|spelling|로마자|"
    r"프랑스어|독일어|스페인어|이탈리아어|포르투갈어|네덜란드어|폴란드어|터키어|베트남어|인도네시아어|스웨덴어|라틴어|"
    r"외국어|원어|여러 나라|각국|French|German|Spanish|Italian|Portuguese",
    re.I,
)
CODE_ASK = re.compile(
    r"코드|코딩|프로그래밍|스크립트|구현|디버깅|리팩토링|알고리즘|자료구조|함수|메서드|클래스|변수|인터페이스|타입|"
    r"컴파일|빌드|에러|예외|스택트레이스|쿼리|정규표현식|정규식|인덱스|커밋|푸시|브랜치|템플릿\s*리터럴|구조\s*분해|클로저|비동기|스레드|프로세스|"
    r"파이썬|자바스크립트|타입스크립트|리액트|노드|러스트|고랭|자바|코틀린|스위프트|도커|쿠버네티스|리눅스|배시|쉘|"
    r"```|(?<![A-Za-z0-9_])(?:python|javascript|typescript|react|node|rust|golang|java|kotlin|swift|cpp|c\+\+|sql|html|css|bash|shell|docker|git|api|json|yaml|regex|http|tcp|udp|linux|cuda|rocm|hip)(?![A-Za-z0-9_])",
    re.I,
)


CODE_HINT = re.compile(r"[=(){};\[\]<>#:]|^\s{2,}|\b(def|class|return|import|const|let|var|function|if|for|while|print|echo)\b")   # v2.9


def code_like_line(line):
    """v2.9: 코드처럼 보이는 줄인가 — ASCII 비율 60% 이상 또는 코드 기호/키워드 포함."""
    s2 = line.strip()
    if not s2:
        return False
    chars = [c for c in s2 if not c.isspace()]
    if not chars:
        return False
    if sum(1 for c in chars if ord(c) < 128) / len(chars) >= 0.6:
        return True
    return bool(CODE_HINT.search(s2))


def in_code_fence_line(text, pos):
    """v2.9: 펜스 안 코드 같은 줄만 True — 마스킹 단계용(인라인 백틱은 면제하지 않음)."""
    fence = False
    i = 0
    while i < pos:
        if text.startswith("```", i):
            fence = not fence
            i += 3
            continue
        i += 1
    if not fence:
        return False
    ls = text.rfind("\n", 0, pos) + 1
    le = text.find("\n", pos)
    if le < 0:
        le = len(text)
    return code_like_line(text[ls:le])


def in_code_span(text, pos):
    """fenced code block(```)과 inline backtick(`)을 분리 추적 — JS/Bash 코드 안의 백틱이 펜스를 깨지 않게 한다."""
    fence = False
    tick = False
    i = 0
    while i < pos:
        if text.startswith("```", i):
            fence = not fence
            if not fence:
                tick = False
            i += 3
            continue
        ch = text[i]
        if not fence:
            if ch == "`":
                tick = not tick
            elif ch == "\n":
                tick = False
        i += 1
    if tick:
        return True
    if not fence:
        return False
    ls = text.rfind("\n", 0, pos) + 1                 # v2.9: 펜스 안이라도 코드 같은 줄만 면제
    le = text.find("\n", pos)
    if le < 0:
        le = len(text)
    return code_like_line(text[ls:le])


def code_identifiers(text):
    """응답 앞부분 코드블록·백틱 안에 나온 식별자를 자동으로 허용 목록에 추가."""
    out = set()
    for blk in re.findall(r"```.*?```|`[^`\n]+`", text, flags=re.S):
        for w in LATW.findall(blk):
            out.add(w.lower())
    return out


def en_bad(ctx, buf, allow, e1_only):
    """buf(아직 안 내보낸 답) 안에서 끝난 영어 쓰레기 단어의 시작 위치(없으면 -1). ctx 는 이미 내보낸 답."""
    text = ctx + buf; off = len(ctx)
    for m in LATW.finditer(text, max(0, off - 64)):
        s, e = m.span()
        if e <= off or s < off: continue
        if e == len(text): break                                  # 단어가 아직 안 끝남
        w = m.group(); lw = w.lower(); prev = text[s - 1] if s else ""; nxt = text[e]
        if nxt.isdigit() or nxt in "_-/.'@#" and e + 1 < len(text) and text[e + 1].isalnum(): continue   # 식별자·URL·축약
        if prev and (prev.isdigit() or prev in "_-/.'@#$%\\"): continue   # 문장 맨 앞 prev=''는 구분자 검사에서 빠짐(버그 수정)
        if "\u00c0" <= nxt <= "\u024f" or "\u00c0" <= prev <= "\u024f": continue   # 병음·로마자 표기(성조·발음 부호)
        if in_code_span(text, s): continue                      # 코드블록·백틱 안 (JS/Bash 백틱 안전)
        if lw in allow or lw in TECH or lw in code_identifiers(text[:s]): continue
        if len(w) >= 4 and (text[e:e+1] == "…" or text[e:e+3] == "..."): return s - off   # E4: 단어 뒤 말줄임표(자기수정 잔영 — quebrada... 아니/, BORO…) — 약어 면제보다 먼저
        if w.isupper() and len(w) <= 6: continue                  # 약어
        if HANGUL(prev): return s - off                           # E1
        if len(w) >= 4 and HANGUL(nxt): return s - off             # E3: 단어 뒤로 한글이 바로 붙음(대소문자 무관 — Such한/Similar하)
        # v2.1: E2 in prose content is safe even with tools (tool_calls never enter en_bad; suppress_tokens stays off for tools)
        if w.islower() and len(w) >= 4:
            j = s - 1
            while j >= 0 and text[j] in " \t": j -= 1
            if j < s - 1 and j >= 0 and HANGUL(text[j]): return s - off   # E2
            if EN_PUNCT and 0 <= j < s - 1 and text[j] in ")]}>」』.!?…,:;":   # v2.3: E2 구두점 다리 — 닫는 구두점·괄호 건너 한자 뒤 소문자 단어(개구괄호· 따옴표·|·- 도리는 안 열음)
                k, steps = j, 0
                while k >= 0 and steps < 6 and text[k] in " \t)]}>」』.!?…,:;": k -= 1; steps += 1
                if k >= 0 and HANGUL(text[k]): return s - off
    return -1


def cyr_bad(ctx, buf, allow):
    """v2.2: 러시아어(키릴) 유출 탐지. 한글과 인접(앞·뒤, 공백 건너뜀)한 2자+ 키릴 단어만 판정 —
    순수 러시아어 답(한글 없음)·코드블록·백틱·괄호 인용·user 메시지에 나온 단어는 통과. 없으면 -1."""
    text = ctx + buf; off = len(ctx)
    start = max(0, off - 64)
    depth = 0
    for ch in text[:start]:
        if ch in "(（": depth += 1
        elif ch in ")）": depth = max(0, depth - 1)
        elif ch == "\n": depth = 0
    i = start
    for m in CYRW.finditer(text, start):
        s, e = m.span()
        while i < s:                                   # 단어 시작까지 괄호 깊이 갱신
            c = text[i]
            if c in "(（": depth += 1
            elif c in ")）": depth = max(0, depth - 1)
            elif c == "\n": depth = 0
            i += 1
        if e <= off or s < off: continue
        if e == len(text): break                                   # 단어가 아직 안 끝남
        j = s - 1
        while j >= 0 and text[j] in SEP: j -= 1
        k = e
        while k < len(text) and text[k] in SEP: k += 1
        if not ((j >= 0 and HANGUL(text[j])) or (k < len(text) and HANGUL(text[k]))): continue   # 한글 인접만
        if depth > 0: continue                                     # 괄호 안 = 의도된 인용
        if in_code_span(text, s): continue                         # 코드블록·백틱 안
        w = m.group()
        if w.lower() in allow: continue                            # user 메시지에 이미 나온 단어
        return s - off
    return -1


def arb_bad(ctx, buf, allow):
    """v2.4: 아랍어 문자 혼입 탐지. cyr와 달리 한글 인접 요건 없음 — 한국어 답의 독립 아랍어는 사실상 전부 혼입.
    코드블록·백틱·괄호 인용·user 메시지에 나온 단어는 통과. 없으면 -1."""
    text = ctx + buf; off = len(ctx)
    start = max(0, off - 64)
    depth = 0
    for ch in text[:start]:
        if ch in "(（": depth += 1
        elif ch in ")）": depth = max(0, depth - 1)
        elif ch == "\n": depth = 0
    i = start
    for m in ARW.finditer(text, start):
        s, e = m.span()
        while i < s:                                   # 단어 시작까지 괄호 깊이 갱신
            c = text[i]
            if c in "(\uff08": depth += 1
            elif c in ")\uff09": depth = max(0, depth - 1)
            elif c == "\n": depth = 0
            i += 1
        if e <= off or s < off: continue
        if e == len(text): break                                   # 단어가 아직 안 끝남
        if depth > 0: continue                                     # 괄호 안 = 의도된 인용
        if in_code_span(text, s): continue                         # 코드블록·백틱 안
        w = m.group()
        if w.lower() in allow: continue                            # user 메시지에 이미 나온 단어
        return s - off
    return -1


_tok_cache = {}


def ban_ids(word):
    """영어 쓰레기 단어의 변형(앞 공백·대소문자) 중 단일 토큰인 것의 id. 여러 토큰 단어의 조각은 흔한 조각일 수 있어 막지 않는다."""
    out = set()
    for v in {word, " " + word, word.lower(), " " + word.lower(), word.capitalize(), " " + word.capitalize()}:
        if v not in _tok_cache:
            try:
                req = urllib.request.Request(UP + "/tokenize", json.dumps({"content": v}).encode(), {"Content-Type": "application/json"})
                _tok_cache[v] = json.load(urllib.request.urlopen(req, timeout=10)).get("tokens") or []
            except Exception:
                _tok_cache[v] = []
        t = _tok_cache[v]
        if len(t) == 1: out.add(int(t[0] if isinstance(t[0], int) else t[0].get("id")))
    return out


def upstream(body):
    req = urllib.request.Request(UP + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=3600)


BOUND = set(" \n\t.,!?;:)]}>\u3002\u00b7")   # 여기까지 오면 단어가 끝난 것으로 보고 내보낸다


def run(body, emit):
    """스트리밍으로 상류를 돌리며 되돌림을 처리. emit(chunk_dict) 로 내보낼 청크를 넘긴다. 반환: 통계.
    답은 단어 경계까지만 내보내고 쓰는 중인 단어(pending)는 붙잡아 둔다 → 같은 자리에서 섞임이 반복되면 그 단어를 버리고 다시 쓴다."""
    base = dict(body); base["stream"] = True; base.setdefault("stream_options", {})["include_usage"] = True
    reasoning, sent, pending = "", "", ""          # sent: 이미 내보낸 답, pending: 붙잡아 둔 쓰는 중인 단어
    rb, events, tries, rbk, masked_any = 0, [], {}, {}, False   # v2.8: rbk = kind별 되돌림 예산, masked_any = 마스킹 발생 여부
    req = base; cont = False; tmpl = None
    msgs0 = body.get("messages") or []
    def _mwords(m):   # v2.2: 대화에 이미 나온 단어(영·키릴)는 허용 — user가 쓴 러시아어도 통과. v2.4: 아랍어 추가
        c = m.get("content")
        s = c if isinstance(c, str) else json.dumps(c or "", ensure_ascii=False)
        return LATW.findall(s) + CYRW.findall(s) + ARW.findall(s)
    _umsgs = [m for m in msgs0 if m.get("role") == "user"]        # v2.7: user messages only (system/tool/prior answers must not poison allow)
    allow = set(w.lower() for m in _umsgs for w in _mwords(m))
    _conv = "".join(json.dumps(m.get("content") or "", ensure_ascii=False) for m in _umsgs)
    cjk_allow = frozenset(c for c in _conv if CJKP.match(c))      # v2.7: char-level allow is hanja/kana only   # v2.6: 대화에 나온 한자·가나는 허용(질문 속 단어 인용)
    last_user = next((m.get("content") for m in reversed(msgs0) if m.get("role") == "user"), "") or ""
    last_u_str = last_user if isinstance(last_user, str) else json.dumps(last_user, ensure_ascii=False)
    is_code_req = bool(CODE_ASK.search(last_u_str)) or (bool(body.get("tools")) and not EN_TOOLS)
    en_on = EN_ON and not EN_ASK.search(last_u_str) and not is_code_req
    cyr_on = CYR_ON and not RU_ASK.search(last_u_str)   # v2.7: code requests keep prose checks (in_code_span covers code)   # v2.2: 코드 요청·러시아어 질문엔 끔
    arb_on = ARB_ON and not AR_ASK.search(last_u_str)   # v2.7   # v2.4: 코드 요청·아랍어 질문엔 끔
    e1_only = bool(body.get("tools")); insist = {}; banned = set(body.get("suppress_tokens") or [])
    def out(text, d_tmpl):
        if not text: return
        d2 = dict(d_tmpl); ch = dict((d_tmpl.get("choices") or [{}])[0]); dl = {"content": text}
        ch["delta"] = dl; ch["finish_reason"] = None; d2["choices"] = [ch]; emit(d2)
    while True:
        r = upstream(req); cut = False; usage = None; finish = None
        echo_left = (sent + pending) if cont else ""; echo_buf = ""
        for raw in r:
            s_ = raw.strip()
            if not s_.startswith(b"data:") or s_ == b"data: [DONE]": continue
            try: d = json.loads(s_[5:])
            except Exception: continue
            if d.get("usage"): usage = d["usage"]
            chs = d.get("choices") or []
            if not chs: continue
            tmpl = tmpl or d
            ch = chs[0]; dl = ch.get("delta") or {}
            rc = dl.get("reasoning_content") or dl.get("reasoning") or ""
            if rc and not cont:
                reasoning += rc
                if dl.get("content") is None:                       # v2.7: reasoning-only delta passes; with content, content is filtered below
                    emit(d); continue
                d_emit = dict(d); c_emit = dict(ch)
                c_emit["delta"] = {k: v for k, v in dl.items() if k != "content"}
                d_emit["choices"] = [c_emit]; emit(d_emit)
            piece = dl.get("content") or ""
            if echo_left and piece:                                 # 이어 쓰기 응답의 앞부분 반복 잘라 내기
                echo_buf += piece
                if echo_left.startswith(echo_buf):
                    if len(echo_buf) < len(echo_left): continue
                    piece = ""; echo_left = ""
                elif echo_buf.startswith(echo_left): piece = echo_buf[len(echo_left):]; echo_left = ""
                else: piece = echo_buf; echo_left = ""
            if piece:
                buf = pending + piece; cpos = -1; kind = "cjk"
                if any(rbk.get(x, 0) < MAX_RB for x in ("cjk", "en", "cyr", "arab")):   # v2.8: kind별 예산
                    k = first_bad(sent + pending, piece, cjk_allow) if (CJK and rbk.get("cjk", 0) < MAX_RB) else -1   # 한자·가나·키릴은 엔진(lang_guard)이 판단: 프록시가 보면 엔진이 허용한 일본어·러시아어 답을 되돌림
                    if k >= 0: cpos = len(pending) + k
                    elif en_on and rbk.get("en", 0) < MAX_RB:
                        cpos = en_bad(sent, buf, allow, e1_only); kind = "en"
                    if cpos < 0 and cyr_on and rbk.get("cyr", 0) < MAX_RB:
                        cpos = cyr_bad(sent, buf, allow); kind = "cyr"   # v2.2: 한글 인접 키릴 단어
                    if cpos < 0 and arb_on and rbk.get("arab", 0) < MAX_RB:
                        cpos = arb_bad(sent, buf, allow); kind = "arab"   # v2.4: 아랍어 단어(인접 무관)
                if MASK_ON and (rb >= MAX_RB or any(v >= MAX_RB for v in rbk.values())):   # v2.8: 한 kind라도 예산 소진 시 마스킹
                    _bp = piece
                    piece = mask_bad(sent + pending, piece, cjk_allow)
                    masked_any = masked_any or len(piece) < len(_bp)
                if cpos < 0 and LOOP_ON:
                    tail = sent[-200:] + buf
                    off = len(tail) - len(buf)
                    m5 = LOOP_RE.search(tail)
                    if m5:
                        unit = m5.group(1)
                        ls = tail.rfind("\n", 0, m5.start(1)) + 1
                        le = tail.find("\n", m5.end())
                        tbl = re.fullmatch(r"[\s|:\-]+", tail[ls:le if le >= 0 else len(tail)])
                        if re.search(r"[^A-Za-z0-9]", unit) and not tbl and not in_code_span(tail, m5.start(1)):
                            if m5.start(1) >= off:
                                cpos = m5.start(1) - off; kind = "loop"   # 생성 중 → 절단+재시도
                            else:
                                kind = "loop"                              # sent에 이미 흐름 → 조기 정지
                if cpos >= 0 and kind in ("en", "cyr"):
                    wm = LATW if kind == "en" else CYRW
                    w = wm.match(buf, cpos).group().lower(); insist[w] = insist.get(w, 0) + 1
                    if insist[w] >= INSIST:                           # 같은 단어를 INSIST 번 고집하면 의도한 용어로 보고 허용
                        allow.add(w); events.append({"pos": len(sent) + cpos, "allow": w}); cpos = -1
                if cpos >= 0 and kind in ("en", "cyr", "loop") and BAN:
                    if kind == "en": w5 = LATW.match(buf, cpos).group()
                    elif kind == "cyr": w5 = CYRW.match(buf, cpos).group()
                    else: w5 = LOOP_RE.match(buf, cpos).group(1)
                    banned |= ban_ids(w5)   # 이어쓰기에서 그 단어를 아예 못 쓰게
                if cpos >= 0:
                    n = tries.get(len(sent), 0); tries[len(sent)] = n + 1; rb += 1; rbk[kind] = rbk.get(kind, 0) + 1
                    events.append({"pos": len(sent) + cpos, "bad": buf[cpos:cpos + 12], "kind": kind, "try": n + 1})
                    pending = (buf[:cpos] if n == 0 else "").rstrip(" \t")   # 1번째: 쓰는 중인 단어 앞부분은 살림, 2번째부터: 단어를 버리고 경계에서 다시. 끝 공백은 버림
                    cut = True; break
                if kind == "loop" and cpos < 0:
                    if pending: out(pending, d); sent += pending; pending = ""
                    events.append({"pos": len(sent), "bad": "loop", "kind": "loop", "stop": True})
                    if tmpl or d:
                        mk = dict(tmpl or d); ch = dict(((tmpl or d).get("choices") or [{}])[0])
                        ch["delta"] = {"content": " (…루프 감지 — 정지)"}; ch["finish_reason"] = None; mk["choices"] = [ch]; emit(mk)
                        d2 = dict(tmpl or d); ch2 = dict(((tmpl or d).get("choices") or [{}])[0])
                        ch2["delta"] = {}; ch2["finish_reason"] = "stop"; d2["choices"] = [ch2]
                        if usage: d2["usage"] = usage
                        emit(d2)
                    return {"rollbacks": rb, "events": events, "usage": usage, "finish": "loop_stop"}
                pending += piece
                b = max((i for i, c in enumerate(pending) if c in BOUND), default=-1)
                while b >= 0 and pending[b] in " \t": b -= 1      # 끝 공백은 붙잡아 둔다(되돌리면 버려서 이어쓰기의 공백 중복을 막음)
                if b >= 0:
                    out(pending[:b + 1], d); sent += pending[:b + 1]; pending = pending[b + 1:]
            if dl.get("tool_calls"):
                if pending:
                    _bp = pending
                    pend = mask_bad(sent, pending, cjk_allow) if MASK_ON else pending   # v2.7: last-word check before tool_calls
                    masked_any = masked_any or len(pend) < len(_bp)
                    if pend: out(pend, d); sent += pend
                    pending = ""
                dd = dict(d); c2 = dict(ch); dl2 = {k: v for k, v in dl.items() if k not in ("content", "reasoning_content", "reasoning")}
                c2["delta"] = dl2; dd["choices"] = [c2]; emit(dd)
            fr = ch.get("finish_reason")
            if fr: finish = fr
        try: r.close()
        except Exception: pass
        if not cut:
            if pending:
                _bp = pending
                pend = mask_bad(sent, pending, cjk_allow) if MASK_ON else pending       # v2.7: stream ending on a banned word
                masked_any = masked_any or len(pend) < len(_bp)
                if pend: out(pend, tmpl or {}); sent += pend
                pending = ""
            if (masked_any or rb) and not RESIDUE.sub("", sent).strip() and tmpl:   # v2.9c: 마커·구두점만 남아도 안내
                note = ("\n\n" if sent and not sent.endswith("\n") else "") + "(외국 문자 출력이 차단되어 표시할 내용이 없습니다)"
                d2 = dict(tmpl); _c = dict((tmpl.get("choices") or [{}])[0]); _c["delta"] = {"content": note}; d2["choices"] = [_c]
                emit(d2); sent = note
            if tmpl:
                d2 = dict(tmpl); ch = dict((tmpl.get("choices") or [{}])[0]); ch["delta"] = {}; ch["finish_reason"] = finish or "stop"; d2["choices"] = [ch]
                if usage: d2["usage"] = usage
                emit(d2)
            return {"rollbacks": rb, "events": events, "usage": usage, "finish": finish}
        n = tries[len(sent)]
        msgs = list(body.get("messages") or []) + [{"role": "assistant", "content": sent + pending, "reasoning_content": reasoning}]
        req = dict(base); req["messages"] = msgs; req["continue_final_message"] = "content"; req.pop("add_generation_prompt", None); cont = True
        if banned and not e1_only: req["suppress_tokens"] = sorted(banned)   # 도구 요청엔 안 보냄(엔진 suppress 는 도구 인자에도 걸림)
        # 이어쓰기는 사고가 프롬프트로 들어가 엔진이 사고 속 가나·키릴(일본어·러시아어 답 신호)을 못 센다 → 여기서 세어 넘김
        if "hanja_filter" not in body:                                    # 문자별로: 일본어 신호는 한자·가나만, 러시아어 신호는 키릴만 풂(v8 lang_guard_allow)
            lift = (4 if len(KANA_RE.findall(reasoning)) >= PLAN_N else 0) | (2 if len(CYR_RE.findall(reasoning)) >= PLAN_N else 0)   # 4 = 약한 해제(v9): 가나 허용, 한글 바로 뒤 한자는 계속 금지
            if lift: req["lang_guard_allow"] = lift | int(body.get("lang_guard_allow") or 0)
        req["temperature"] = 1.0 if kind == "loop" else (RETRY_TEMP if n <= 1 else (0.7 if n == 2 else 1.0))


class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _plain(self, method, data=None):
        req = urllib.request.Request(UP + self.path, data=data, method=method, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r: payload, code = r.read(), r.status
        except urllib.error.HTTPError as e: payload, code = e.read(), e.code
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(payload))); self.end_headers(); self.wfile.write(payload)

    def do_GET(self): self._plain("GET")

    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if not self.path.startswith("/v1/chat/completions"):
            if (os.environ.get("KG_FIM") == "1" and re.search(r"/completions?$", self.path.split("?")[0])
                    and "/chat/" not in self.path):   # v2.9: FIM 클라이언트용 탈출구(필터 미적용)
                return self._plain("POST", data)
            if re.search(r"/completions?$|/responses$|/completion$", self.path.split("?")[0]):   # v2.7: bypass paths
                self.send_response(403); self.send_header("Content-Length", "0"); self.end_headers(); return
            return self._plain("POST", data)
        body = json.loads(data); stream = bool(body.get("stream")); t0 = time.time()
        try:
            if stream:
                self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.send_header("Cache-Control", "no-cache")
                self.send_header("Transfer-Encoding", "chunked"); self.end_headers()
                def emit(d):
                    b = b"data: " + json.dumps(d, ensure_ascii=False).encode() + b"\n\n"
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(b), b)); self.wfile.flush()
                st = run(body, emit)
                b = b"data: [DONE]\n\n"; self.wfile.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(b), b)); self.wfile.flush()
            else:
                acc = {"content": "", "reasoning_content": "", "tool_calls": {}}; meta = {}
                def emit(d):
                    meta.setdefault("id", d.get("id")); meta.setdefault("model", d.get("model"))
                    for ch in d.get("choices") or []:
                        dl = ch.get("delta") or {}
                        acc["content"] += dl.get("content") or ""; acc["reasoning_content"] += dl.get("reasoning_content") or dl.get("reasoning") or ""
                        for tc in dl.get("tool_calls") or []:
                            c = acc["tool_calls"].setdefault(tc.get("index", 0), {"id": tc.get("id"), "type": "function", "function": {"name": "", "arguments": ""}})
                            fn = tc.get("function") or {}; c["function"]["name"] += fn.get("name") or ""; c["function"]["arguments"] += fn.get("arguments") or ""
                            if tc.get("id"): c["id"] = tc["id"]
                st = run(body, emit)
                msg = {"role": "assistant", "content": acc["content"], "reasoning_content": acc["reasoning_content"]}
                if acc["tool_calls"]: msg["tool_calls"] = [acc["tool_calls"][k] for k in sorted(acc["tool_calls"])]
                out = {"id": meta.get("id"), "object": "chat.completion", "model": meta.get("model"),
                       "choices": [{"index": 0, "message": msg, "finish_reason": st.get("finish") or "stop"}], "usage": st.get("usage"), "ko_guard": {"rollbacks": st["rollbacks"], "events": st["events"]}}
                p = json.dumps(out, ensure_ascii=False).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(p))); self.end_headers(); self.wfile.write(p)
            if LOG:
                with lock, open(LOG, "a") as f: f.write(json.dumps({"t0": t0, "sec": round(time.time() - t0, 2), "stream": stream, "rollbacks": st["rollbacks"], "events": st["events"]}, ensure_ascii=False) + "\n")
        except urllib.error.HTTPError as e:
            err_body = e.read()
            if not stream:
                self.send_response(e.code); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err_body))); self.end_headers(); self.wfile.write(err_body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *a): pass


http.server.ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
