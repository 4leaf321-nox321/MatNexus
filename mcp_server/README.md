# MatNexus MCP 서버

AI(Claude 등)가 MatNexus 의 재료·물성을 직접 묻게 하는 자리. 설계 판단은
[docs/[계획] MCP 서버.md](../docs/%5B%EA%B3%84%ED%9A%8D%5D%20MCP%20%EC%84%9C%EB%B2%84.md)
에 있다.

**이 서버는 권한을 판정하지 않는다.** 받은 토큰을 백엔드로 넘기기만 하고, 무엇을
볼 수 있는지는 지금 있는 권한 코드가 정한다 — 당신이 화면에서 볼 수 있는 것만
보인다.

## 1. 토큰 발급

MatNexus 화면 → **내 계정 → 토큰** 에서 개인 토큰(PAT)을 만든다. `mnx_pat_…`
평문은 **그 자리에서 한 번만** 보이니 받아 적는다.

> 로그인 세션 토큰(JWT)을 쓰지 말 것. 짧게 살아서 하루에도 몇 번씩 등록이 깨진다.

## 2. 서버 기동

```powershell
cd F:\data\0_Program\66_MatNexus\mcp_server
py -m venv .venv                      # 처음 한 번
.\.venv\Scripts\pip install -r requirements.txt
$env:MATNEXUS_API_BASE = 'http://127.0.0.1:8010/api'
.\.venv\Scripts\python server.py
```

**백엔드 venv 와 섞지 않는다.** SDK 가 언제든 프레임워크 판을 올릴 수 있고, 그때
앱이 인질이 되면 안 된다(ReportArchive 는 그것으로 FastAPI 와 충돌했다).

환경변수:

| 이름 | 기본 | 뜻 |
| --- | --- | --- |
| `MATNEXUS_API_BASE` | `http://127.0.0.1:8010/api` | 백엔드 주소 |
| `MATNEXUS_MCP_HOST` | `127.0.0.1` | 바인딩 |
| `MATNEXUS_MCP_PORT` | `8012` | 포트 |
| `MATNEXUS_MCP_ALLOWED_HOSTS` | (없음) | **밖에 열 때 필수** — 쉼표로 구분 |
| `MATNEXUS_MCP_TRANSPORT` | `streamable-http` | `stdio` 로 바꾸면 개인 연결 |
| `MATNEXUS_MCP_FILE_DIRS` | (없음) | 파일 경로 인자(`base_deck_path` · `deck_path` · `import_catalog_batch`)로 읽어도 되는 폴더 — 세미콜론으로 구분. `backend\.env` 의 `MCP_FILE_DIRS` 로도 준다 |

**밖에 열 때는 허용 Host 를 반드시 준다.** 안 주면 기동이 거절된다 — 목록 없이
열면 DNS rebinding 보호가 무의미해지기 때문이다.

**파일 경로 인자는 서버 기계의 경로다**(2026-11-28). 이 PC 에만 연 서버(127.0.0.1 · stdio)는
그대로 읽지만, 밖에 연 서버는 `MATNEXUS_MCP_FILE_DIRS` 를 적어야 그 폴더 안만 읽는다(안 적으면 거절 —
글자 인자 `base_deck` · `deck` 로 넘긴다). UNC 경로(`\\host\share`)는 늘 거절한다. 전에는 아무 경로나
열어 서버에 어떤 파일이 있는지 알려 줬고, UNC 면 서비스 계정이 밖으로 SMB 접속을 했다.

## 3. 클라이언트 등록

**화면이 완성된 설정을 준다.** 「내 정보 → AI 도구에 등록하기」 에서 쓰는 도구를
고르면 토큰이 채워진 채로 나온다(Claude Code · Claude Desktop · Codex CLI ·
Gemini CLI). 토큰을 막 발급한 자리에서 바로 복사하는 것이 가장 짧은 길이다 —
평문은 그 화면을 벗어나면 다시 못 본다.

손으로 적는다면 Claude Code 는 이렇다:

```powershell
claude mcp add --transport http matnexus http://127.0.0.1:8012/mcp `
  --header "Authorization: Bearer mnx_pat_..."
```

**설정 파일로 붙이는 도구(Claude Desktop · Codex · Gemini)는 HTTP 서버를 직접 못
적는다.** `npx mcp-remote` 브리지를 거치고, 그래서 Node.js 가 필요하다 — 화면이
주는 설정에 이미 들어 있다. 헤더 값에 공백이 있어(`Bearer mnx_pat_…`) args 에
그대로 적으면 도구에 따라 잘리므로, env 로 넣고 `${AUTH}` 로 참조한다.

**주소는 서버가 준다**(2026-10-03). 화면은 백엔드 `.env` 의 `MCP_PUBLIC_URL` 을 쓰고, 없을 때만
지금 보는 호스트의 8012 로 짐작하며 그렇다고 말한다(`GET /api/auth/mcp-connection`).

### HWAX 포털에서 붙는 사람은 토큰을 안 만든다 (ADR 0056)

포털의 Claude 는 포털 공용 게이트웨이(`<포털>/mcp-gw/mcp`)에 포털 토큰으로 한 번 붙고, 게이트웨이가
공유 비밀로 그 사람의 **읽기 전용** MatNexus 토큰을 받아 간다(`POST /api/auth/sso`, 백엔드
`HEAX_SSO_SECRET`). SSO 가 아니고 계정도 안 만든다. 포털 경유 쓰기는 미리보기까지다. 켜는 순서 ·
포털 쪽에 더할 것은 [연동-HWAX-포털.md](../docs/연동-HWAX-포털.md).

게이트웨이로 붙으면 도구 이름이 `mcp__hwax__<도구>` 이고, 다른 앱과 겹치면 `mcp__hwax__matnexus_<도구>`
다. 그래서 안내(`GUIDE.md`)에는 어느 쪽 이름도 박지 않는다(`tests/architecture/test_mcp_skill.py`).

### (선택) 스킬

`skill/matnexus/SKILL.md` 는 **스텁**이다 — 안내 본문은 없고(서버가 `get_guide` 로 준다), 두 연결의 도구
이름을 모두 자동 허용해 도구마다 허용 확인을 받지 않게 한다. 안 깔아도 동작한다.

```powershell
New-Item -ItemType Directory -Force "$HOME\.claude\skills" | Out-Null
Copy-Item -Recurse skill\matnexus "$HOME\.claude\skills\matnexus"   # 한 번만
```

도구를 더했으면 그 파일의 `allowed-tools` 에 게이트웨이 이름 둘을 더한다 — 빠지면
`tests/architecture/test_mcp_skill.py` 가 잡는다.

## 4. 안내는 서버가 들고 있다

`guide/GUIDE.md` 를 **매 호출 다시 읽는다.** 고치면 재시작 없이 반영되고, 쓰는
사람이 사본을 복사해 둘 필요가 없다 — ReportArchive 는 안내를 클라이언트 쪽에
뒀다가 *"복사 안 한 사람에게는 개선이 전혀 전달되지 않는"* 문제를 겪었다.

`<!--@ 이름 -->` 마커로 절을 나눈다. `get_guide("units")` 처럼 한 절만 받을 수 있다.

### 도구 호출은 백엔드가 센다 (2026-10-02)

도구가 끝날 때마다 이 서버가 백엔드에 `POST /usage/mcp-calls`(도구 이름 · 성공 여부 · 걸린
ms)를 알린다 — 「관리 → 사용 현황」 의 MCP 숫자가 여기서 온다. **그 토큰의 주인 몫으로** 센다.
`@mcp.tool()` 을 감싼 것이라(`usage_report.counted`) 새 도구도 저절로 세어진다. 보고가 실패해도
도구의 답은 그대로 나간다. 도구 하나가 백엔드를 여러 번 부르므로 API 요청 수(`X-Client: mcp`)와
도구 수는 다르다 — 둘 다 그 화면에 있다.

## 5. 지금 있는 것 (도구 134개)

**전부 한 번에 불러 보려면 `probe.py` 를 돌린다** — 진짜 MCP 클라이언트로 한 바퀴
돈다(아래 「실측으로 잡은 것」 참조). 화면이나 curl 로는 안 보이는 층이 있다.
프로브가 **부르지 못한 도구**를 끝에 적어 준다 — 새 도구를 더했으면 그 목록에서
빠질 때까지 프로브에 자리를 만든다(도구를 더해 놓고 한 번도 안 불러 본 자리가
실제로 생겼다: 2026-09-18 의 `create_commission`).

**쓰는 도구는 전부 `dry_run=True` 가 기본이다.** 미리보기를 사람에게 보이고,
사람이 「그대로」 라고 말한 뒤에 `dry_run=False` 로 다시 부른다. 아래 표에서
★ 가 붙은 것이 실제로 무언가를 바꾸는 도구다.

**재료 · 시험은 이름 · 번호로도 받는다** — 정확히 같은(이름 · 별칭 · 번호) 것 하나면 그것으로
본다. 정확히 같지 않은데 포함 검색에 하나만 걸리면 **읽기는 그것으로 보고 답에 `resolved_from` ·
`matched` 를 달고, 쓰기(`dry_run` 을 받는 도구)는 후보로 되묻는다**(2026-11-15). 쓰기 도구가 해소
함수에 `write=` 를 넘기는지는 `tests/architecture/test_mcp_tools.py` 가 본다.

### 먼저 읽는 것

    get_guide(topic?)                  규약 — 단위·값의 무게·층·흐름
    platform_summary()                 무엇이 얼마나 있나 — 규모부터 안다
    get_taxonomy()                     분류 체계와 지금 DB 의 분포
    convert_unit(from, value | values, to?)  환산은 **서버가** — AI 가 곱하지 않게
    list_condition_fields(test_type)   조건 칸의 키 — 의뢰·시험 조건을 적기 전에
    matnexus://guide                   같은 안내를 리소스로

### 찾기 — 이름을 모를 때의 손잡이

    search_all(q, mode, kind?)         한 칸으로 무엇이든 (일치·포함·유사성)
    search_materials(query, ...)       사내 재료 (번호·이름·별칭·분류)
    resolve_property(name)             물성 이름 → 물성 키 **값을 묻기 전에**
    find_by_property(property, unit,   값으로 재료를 찾는다
                     near|min|max)
    get_criteria(재질, failure_mode,   허용치 — 문헌 값을 재질 · 고장모드 · 지표 · 시험법으로 묶어
      metric, test_method, max_tier)   줄마다 대표 · 하한 · 상한 · 응력 성분 · 출처 · 등급(문헌만)
    get_property_classification(       물성 분류 — 분야 › 물성군 › 물성(ADR 0054).
                     field?)           분야를 주면 군 안의 물성까지

### 사내 재료

    get_material(material_id)          기본 칸·선언 물성·카드·문헌 연결. 기본 칸(밀도 · 푸아송비)도
                                       근거(출처 · 근거 문서 · 문헌 등급)를 싣는다 — 없으면 「출처 모름」
    list_material_parts(material_id, q?, ...)  이 재료가 쓰인 부품 — 제품 · 사업부별 수
    get_parameter_sets(material_id)    모델 파라미터 벌 (Anand·Prony·Ogden)
    list_cards(material_id?, status?,  물성 카드 목록 — q 는 이름 · 카드 번호 · 재료 번호,
               q?, asked?, test_type?, asked 면 확정 요청 온 초안만, test_type · owner 로 거른다.
               owner?, offset?)        50장이 넘으면 next_offset 을 offset 으로
    list_card_blocks()                 카드가 담을 수 있는 갈래 — 「점탄성은 어디에」
    get_card(card_id)                  카드 하나 — 덱에 실릴 값 그대로. 번호(C-000038) · 이름도 받는다
    list_samples(material_id)          시료 — 로트·업체·시편 수·시험 수
    get_sample(sample_id)              시료 하나 — 시편 목록과 **밀시트 대조**
    list_groups(material_id)           묶음 결과 — 속도별·Prony·확장 묶음(없으면 create_group)

### 등록 — 재료 · 시료 · 시편 (**새 낱말은 안 만든다**)

    ★ create_material(family, category, 재료 하나. 미리보기가 **지어질 이름**과
                      grade, ...)        **비슷한 이름**을 준다
    ★ create_sample(material_id, ...)   로트 하나. 미리보기가 **같은 로트**를 짚는다
    ★ create_specimen(sample_id, ...)   자른 조각 하나. 번호는 서버가 방향별로 매긴다.
                                       치수는 mm(조회 응답은 m) — 두께 0.1 mm · 폭 · 게이지
                                       1 mm 아래면 경고만 싣는다

Family·Category·Grade·제조사·유통사·시편 규격은 **기준정보**라, 목록에 없는 값이면
도구가 아무것도 안 만들고 비슷한 값을 후보로 준다(ADR 0032). 정말 새 등급이면 사람이
화면에서 세운다 — 관리자 토큰이어도 같다. 권한의 문제가 아니라 **AI 가 쓸 낱말을
새로 지어내지 않는다**는 규약이고, 그럴듯한 등급 이름을 짓는 일은 AI 가 가장 잘하는
일이라 틀린 날에도 아무도 못 본다. 판정은 `term_gate.py` 에 따로 떼어 뒀다
(`tests/unit/test_mcp_term_gate.py`).

새 값은 **따로, 일부러** 세운다(2026-10-14, ADR 0061) — 등록 도구가 지나가며 세우지 않고,
비슷한 값을 사람에게 보인 뒤 아래 도구로 세운다. 세울 권한(자료 관리자)은 서버가 판정한다.

    ★ create_vocabulary_term(...)      기준정보 새 값 — 미리보기가 비슷한 값을 보인다
    ★ add_vocabulary_alias(...)        같은 실물의 다른 표기 → 정본 값에 별칭 (시스템 관리자)
    ★ upload_test_run(specimen, ...)   시험 파일을 시편에 올린다 — 글은 content, 바이너리는
                                       content_base64(10MB 까지). 읽기는 뒤에서 돈다.
                                       미리보기가 고를 수 있는 형식(`formats`)을 보인다.
                                       잰 곡선이 아니면 curve_origin(deck_restored · digitized ·
                                       synthetic) — 안 적으면 실측
    ★ reparse_test_run(run, key?)      원본에서 다시 읽는다 — 형식 고정 · "auto"(고정 풀기) ·
                                       안 주면 그대로. 미리보기가 형식 목록 · 읽기 오류
    ★ import_test_summaries(...)       곡선 없이 요약값 표로 시험을 넣는다(화면의 「표로 시험 입력」)
                                       — 미리보기가 줄마다 new · existing · rejected 와 이유

### 문헌 카탈로그 → 사내로 받아 오기

    search_catalog(query, category?,   문헌 재료 찾기 (출처·등급이 붙는다) — subsystem ·
                   domain?, offset?)   manufacturer 로도 좁힌다
    get_catalog_material(id, domain?)  물성 전부 — 값·조건·등급·출처. 곡선 · 산점은 벌 머리만,
                                       계수 묶음 항은 property_keys 로 콕 집을 때만, 관리 표지는 뺀다
    get_catalog_series(series_id)      곡선 · 산점 한 벌의 점(ADR 0072 — 상세에는 안 실린다)
    preview_synthetic_curve(id)        덱이 스칼라로 지을 합성 소성 곡선 — 실측 아님
    get_catalog_parameter_sets(id)     받아 갈 파라미터 벌 후보
    compare_catalog_materials(ids)     여럿을 한 표로 (최대 8종)
    match_bom(text)                    부품표를 붙여 후보를 찾는다
    how_to_measure(property_key)       이 물성은 무엇으로 어떻게 재나 · 우리 장비(TestScope 에 물음)
    measurement_gaps()                 재는 법을 모르는 물성 — 측정 지식의 빈 칸
    ★ link_catalog_material(material_id, 사내 재료 ↔ 문헌 재료. id 를 비우면 지금 연결과
        catalog_material_id?)          **서버의 연결 후보**(등급 · 별칭이 같은 것)만. 재료당 하나라
                                       다시 이으면 갈아 끼운다 — 미리보기의 `replaces` 가 지금 연결
    ★ adopt_catalog_values(...)        문헌 값 → 선언 물성 (스냅샷)
    ★ adopt_parameter_set(...)         파라미터 한 벌을 통째로
    ★ create_declared_card(...)        적어 둔 값만으로 카드 초안 — `block_keys` 로 항목란을 골라 싣는다

### 문헌 카탈로그에 직접 넣기 — **출처 없는 값은 안 받는다**

    ★ add_catalog_property(...)        카탈로그에 없는 물성 (키는 `local.` 으로, 관리자)
    ★ add_catalog_material(...)        카탈로그에 없는 문헌 재료
    ★ add_catalog_value(...)           값 + 단위 + 조건 + 방법 + 등급 + 출처 (미리보기 기본)
    ★ delete_catalog_value(id)         직접 넣은 값만 (넣은 사람·관리자) — 미리보기가 기본
    ★ add_catalog_series(...)          곡선 · 표 · 계수 묶음 한 벌을 한 번에 (미리보기 기본, ADR 0067)
    ★ delete_catalog_series(id)        직접 넣은 한 벌을 점과 함께 (넣은 사람·관리자) — 미리보기가 기본
    ★ import_catalog_batch(path)       반입 묶음 파일 하나를 한 번에 (자료 관리자, 미리보기 기본, ADR 0068)
      get_catalog_batch(key?)          반입 묶음 — 줄 수 · 라이선스 · 사내가 받아 간 값 수
    ★ deprecate_catalog_property(...)  키를 지우지 않고 폐기 — 후속 키를 가리킨다 (관리자)
    ★ migrate_catalog_property(...)    폐기된 키의 값·매핑·별칭을 후속 키로 (미리보기 기본, 관리자)

### 카드 짓기 — **초안까지만**

    preview_card_fit(...)              경화식들을 견준다 — **RMSE 로 고르지 마라**
    ★ create_card_from_tests(...)      시험에서 나온 값으로 카드 초안
                                       (둘 다 `basis` — 대표 곡선 평균 · 중앙값 · 상한 · 하한, ADR 0041 ·
                                       외삽 `extrapolate_to` · 두 식 혼합 `blend_*`, VOC 42)
    ★ create_group(plugin_id, test_run_ids, options?)  묶음(글로벌 피팅)을 만든다 — 속도별 · Prony 여럿 ·
                                       응력완화 + DMA 마스터커브 등. 미리보기는 계산하지 않고 시험마다 종류 ·
                                       채택 결과 · 대표 마스터커브 · 보류 · 재료 하나를 본다(`problems`). 모르는
                                       plugin_id 면 고를 수 있는 묶음(`kinds` — needs · needs_by_type · params)
    ★ create_card_from_group(...)      묶음에서 — 속도 의존·점탄성·확장 묶음을 한 길로
    ★ create_viscoelastic_card(...)    Prony 적합 하나에서 점탄성 카드 초안
    ★ create_lve_card(...)             DMA 변형률 스윕의 선형 탄성률 카드 초안
    ★ create_dma_temperature_card(...) DMA 온도별 저장 탄성률 카드 초안 — 시험마다 그 주파수의 표(시편 평균,
                                       average=grid · union · matched — 기본은 화면과 같은 grid,
                                       미리보기는 서버가 평균한 결과 average_preview 를 준다)

    ★ set_card_status(card, action)    publish(초안 → 확정) · deprecate(사용 중지) ·
                                       restore(사용 중지 → 초안) — 자료 관리자만
    ★ request_review(card | material)  자료 관리자에게 부탁 — 카드 확정 요청 · 선언 값 승인 요청
    ★ add_card_remark(card, comment)   카드에 코멘트(확정하지 않는 사유 · 검토 의견)

카드는 언제나 초안으로 생기고, 확정은 **따로 일부러** 한다(2026-10-14, ADR 0061 — 그전에는
사람만 화면에서 했다). 미리보기가 카드의 경고(외삽 · 네킹 · 합성 · 표본 1)를 함께 준다.
AI 가 상태를 바꾸면 자료 관리자에게 알림이 간다(채택도, 2026-10-15) — 토큰 주인에게도.

### 시험과 처리

    get_master_curves(test_run_id)    DMA 마스터커브 — 기준 온도·이동 모델·대표
    get_prony_fits(master_curve_id)   Prony 벌 — at_bound 가 있으면 외삽 중
    ★ build_master_curve(run, T_ref)  스윕을 기준 온도(잰 온도 중 하나, K)로 겹친다 — wlf ·
                                       arrhenius · manual, 장비가 겹친 표는 import_curve_key
    ★ fit_prony(master_curve_id)      Prony 벌을 맞춘다 — terms 를 비우면 완화시간을 자릿수마다 둔다

    list_inbox(status?, scope?,        장비가 떨어뜨린 파일들 — status 를 비우면 등록된 것도 섞인다,
               connector_id?, offset?) scope=all 이면 전사
    list_test_runs(material_id?, ...)  시험 목록
    get_test_run(test_run_id)          조건·시편·채택된 처리 결과 · 곡선 출처(curve_origin)
    curve_quality(test_run_id)         곡선이 잰 곡선처럼 생겼나 — 출처 · 첫 점 응력 · 꺾임 · 기울기
                                       대 영률. 출처와 모양이 어긋나면 agreement 경고(ADR 0096)
    list_specimens(material?, q?, ...) 시편을 재료를 거치지 않고 — 규격·방향으로
    ★ relocate_specimens(ids, 두께)    다른 두께의 같은 재료로 — 걸린 카드는 미리보기가 보인다(ADR 0042)
    ★ move_samples(ids, 받을 재료)    시료째 고른 재료로(분류가 같아야) — 걸린 카드는 미리보기가 보인다(VOC 59)
    ★ merge_materials(재료, 받을 재료)  두 번 등록한 재료를 하나로 — 값이 다르면 받는 재료 우선, 옛 재료는 휴지통(VOC 59)
    get_specimen(specimen_id)          치수와 **그것이 어디서 온 값인지**
    list_processing_steps(test_type?)  돌릴 수 있는 단계와 **인장 표준 순서**
    list_processing_inputs(run_id)     `@` 로 꽂을 수 있는 값 (시편 치수·단면적) + 규격이 정한 처리 옵션
    list_recipes(test_type?)           사람이 합의해 둔 단계 묶음
    list_processing_results(run_id)    시험 하나의 처리 결과 전부 — 채택 안 된 시도까지
    get_result_curve(result_id)        결과 곡선 + 자르기 전 앞쪽 곡선 · E 선 · 오프셋 선 ·
                                       항복점 — 채택 전에 E 를 본다(ADR 0053)
    ★ assign_inbox_item(...)           인박스 파일 → 어느 시편의 어느 시험
    ★ run_processing(...)              곡선에 처리를 돌린다 (미리보기가 기본)
    ★ run_batch_processing(...)        여럿에 같은 처리 — **실패를 사유별로 묶는다**
                                       레시피 키만 주면 서버가 지금 판으로, 미리보기도 서버가 돌린다
    ★ save_recipe(...)                 레시피 저장 — 부서가 함께 쓴다
    ★ update_recipe(key, label?, ...)  레시피 이름 · 설명만 — 단계는 그대로
    ★ adopt_results(items)             채택 · 채택 거두기(result_id=null) — 최대 50건, 미리보기가
                                       시험마다 지금 → 바꿀 것. 되돌리기는 previous_adopted_id

### 정의 짓기 — AI 가 규약을 만드는 자리

    list_formulas(kind?)              등록된 계산식 — 적합식·값 단계·열 단계 (ADR 0030)
    formula_vocabulary()              식에 적을 수 있는 열·스칼라·함수 — 짓기 전에
    preview_formula(spec, result_id)  식을 **저장 없이** 채택 결과 하나에 돌려 본다

    inspect_device_file(sample_text)   앞 몇십 줄로 구조를 읽는다
    check_format_profile(...)          지은 정의를 표본에 대고 검사 **저장 전에**
    list_export_profiles()             저장된 해석용 정의 — 짓기 전에 있는지 본다
    scan_deck_format(deck_text, card)  예제 덱 → 바로 쓸 정의 초안(`definition`)
    export_definition_grammar()        해석용 정의의 문법 — 정본(코드 설명) 그대로
    preview_export_profile(def, card)  정의를 **저장 없이** 실제 카드로 그려 본다
    ★ save_export_profile(...)         해석용 정의 저장 — 감사에 「AI 경유」 로 남는다. 있는 정의를
                                       고칠 때 켜짐 · 꺼짐은 안 바꾼다(켜고 끄기는 아래 도구로 따로)
    ★ set_export_profile_active(key,   켜진 정의만 내보내기 메뉴에 선다 — 같은 형식이 둘 켜지면
                                is_active) 메뉴에 두 줄

### 사내 물성 들이기 — 전용 물성(eCAE 등)을 카드 · 덱까지

    list_property_items(level?)        사내 물성 항목 — 이름 · 차원 · 단위 · 붙는 곳
    ★ add_property_item(...)           사내 물성 항목 추가 — 차원 · 기호 · 붙는 곳까지
    ★ link_property_item(...)          항목 ↔ 물성 키. 서버 후보인지 알려 준다 (관리자)
    ★ save_card_block(...)             카드 항목란 — 칸의 물성 키 · 차원을 서버가 검사 (관리자)
    ★ set_declared_values(...)         재료에 선언 값 — 입력 단위 그대로, 서버가 SI 로
    draft_test_type(key, label, ch)    시험법 초안과 충돌 검사 — 저장하지 않는다
    ★ save_test_type(...)              시험법 저장(새로 · 고침). 고칠 때 안 준 칸은 그대로
    ★ save_format_profile(...)         부서가 그 장비를 읽는 방법이 된다
    ★ classify_properties(rows)        물성 분류 밀어 넣기 — 줄마다 분야 › 군 › 물성(키).
                                       미리보기에 오류가 하나라도 있으면 안 들어간다 (관리자)

### SP 코어 온톨로지 — 받은 것을 기준정보 · 물성에 잇기 (ADR 0063)

SP(Standard Platform)의 코어(부서 · 기관 · 장비 · PLM · 물성 …)를 MatNexus 가 하루 한 번 받아 둔다.
어느 SP 타입이 어느 기준정보 축인지는 코드가 정하지 않는다 — 운영에서 대조해 보고 사람이 확인한다.
연결은 기록일 뿐 아직 값을 잠그거나 덮지 않는다.

    sp_core_status()                   받아 둔 타입 · 건수 · 칸 · 연결 수, 최근 받기의 오류 · 경고
    find_sp_core_objects(type?, q?,    받은 객체 찾기. type + key 면 하나를 선 · 연결과 함께
                         offset?)
    match_sp_core(sp_type, target)     SP 타입 ↔ 기준정보 축(term + vocabulary) · 물성 · 물성군 ·
                                       분야 대조 — 후보(하나에만 맞음) · 애매함 · SP 에만 있는 것
    ★ link_sp_core(items)              잇기 — 미리보기 기본, 오류 한 줄이면 하나도 안 잇는다 (자료 관리자)
    ★ unlink_sp_core(link_ids)         끊기 — 미리보기 기본 (자료 관리자)
    ★ sync_sp_core(full?)              받기를 지금 부른다 — 워커가 돈다 (자료 관리자)

### 덱

    list_unit_systems()                낼 수 있는 단위계 — 뽑기 전에 고른다
    deck_readiness(material)           이 재료로 어느 솔버 형식이 나오나 · 안 나오면 무엇이 없고
                                       어디서 채우나 — 덱을 시도하기 전에
    render_card_deck(card, fmt,        카드 하나 → 덱 본문. **units 를 꼭 넘겨라**
                     units)
    check_card_deck(card, fmt, units,  뽑은 덱을 되읽어 카드와 대조 — 건네기 전에. 짝 카드 ·
                    expect?, ...)      파단 칸(with_card · fail_from_elongation)도 뽑을 때와 같게
    build_deck(rows, units,            부품 여럿 → 덱 한 파일. 파일로 건네려면
               include_text)           include_text=True (500줄 넘으면 잘린다). 소성 없이 나간
                                       줄은 fallbacks(on_missing_yield="reject" 면 뺀다), 줄마다
                                       계보는 rows, 받는 쪽 덱의 ro · e · pr 은 keep_deck_values
    card_lineage(card | deck)          덱 값의 출처를 거꾸로 — 카드 · 재료 · 근거 시험 · 값마다
                                       출처. 덱 글자면 머리 주석을 MID 에 묶는다
    get_verify_kit(card, fmt)          1요소 검증 모델 — 모델 · 재료 덱 · 기대 응답(README)을
                                       파일마다 글로. 늘 mm · N · tonne

### 통계 — 흩어짐

    get_distribution(material, test_type, 정규·로그정규·와이블을 나란히 — best 를
                     orientation, scalar_key?) 그대로 옮기지 마라, delta_aicc 를 봐라
    spec_gap(material?, limit)        선언한 값 vs 잰 값 — 차이가 큰 것이 위로
    spread_by_group(scalars?, group_by) 재료군·분류별 상자그림 — 이상치가 재시험 후보

    get_statistics(material_id, ...)   반복 시편의 평균·SD·CV·이상치 (묶음=시험법+방향)
    compare_material_statistics(ids)   여러 재료를 한 표로

### 측정 의뢰 — 「이 물성이 없다」 의 끝

    list_commissions(scope?, status?,  누가 무엇을 왜 재 달라고 했고 어디까지 됐나
                     q?, offset?)
    get_commission(commission_id)      항목·붙은 시험·진행률·이력
    ★ create_commission(...)           작성 중으로 짓는다. submit=True 면 바로 낸다 (미리보기 기본)
                                       lab 을 비우면 TestScope 기준 받는 부서 추천(lab_suggestions)
    ★ change_commission_status(...)    의뢰 · 접수 · 시험 시작 · 보류 · 결과 전달 · 완료 · 반려 —
                                       갈 수 있는 곳은 서버가 정한다(`allowed`)
    ★ assign_commission(id, assignee)  담당자 — 받는 부서 멤버에서 이름으로 찾아 준다
    ★ link_commission_run(...)         항목에 시험 붙이기 · 떼기 — 받는 쪽, 접수 뒤

`measurement_gaps` · `property_coverage` 가 「없다」 고 답했을 때 거기서 멈추지 않는
길이다. **내는 것은 사람이 「내라」 고 할 때만** — 받는 부서에 알림이 가고 일정이 잡힌다.

### 이어짐 — 온톨로지

    get_ontology()                     이 시스템의 지도 — 종류마다 **들머리**가 붙는다
    related(kind, id, relation?)       이 마디 옆에 무엇이 있나
    find_path(from, to)                이 둘이 어떻게 이어지나
    get_handbook_section(section_id)   핸드북 절 하나를 펼친다

## 6. 고쳤으면 이렇게 확인한다

**HTTP 로 멀쩡한 것이 MCP 로는 죽어 있을 수 있다.** 도구가 죽어도 `pytest` 도
프론트 빌드도 그것을 못 본다 — MCP 로만 드러나는 층이 있다(아래 「실측으로 잡은
것」). 그래서 확인은 세 겹이다.

| 고친 것 | 정적 | 프로브 | AI |
| --- | :---: | :---: | :---: |
| 도구를 더하거나 반환 모양을 바꿨다 | ● | ● | |
| 도구 설명·`guide/GUIDE.md` 를 고쳤다 | | | ● |
| 백엔드 응답 모양을 바꿨다 | ● | ● | |
| 응답이 커질 수 있는 자리를 건드렸다 | | ● | ● |

**① 정적** — `backend/tests/architecture/test_mcp_tools.py`. `openapi.json` 과
대조해 「배열을 주는 경로를 그대로 돌려주는데 반환 표기가 `dict`」 인 도구를
잡는다. 전체 스위트에 들어 있으니 따로 부를 일은 드물다.

같은 파일이 **설명의 예산**도 건다(2026-10-03) — 도구 하나 2,000자, 전부 66,000자(올린 내력과
이유는 `DESCRIPTIONS_BUDGET` 옆에 — 마지막은 2026-11-17, 64,000 에서).
도구 목록은 클라이언트가 대화마다 싣는 상주 비용이라, 도구를 더하거나 설명을 늘렸으면
크기를 잰다:

```powershell
cd mcp_server
.\.venv\Scripts\python.exe tool_budget.py        # 큰 것부터 20개와 합계(--all 이면 전부)
```

실측(2026-10-03): 96개의 목록이 104,331자 — 설명 49,552 · 인자 스키마 36,794 · 반환
스키마 8,498. 예산에 걸리면 설명의 예시 · 배경을 `get_guide` 로 옮기거나(안내는 부를
때만 실린다) 안 쓰는 도구를 뺀다 — 부른 횟수는 `usage_report.py` 가 센다.

**② 프로브** — 도구 전부를 진짜 MCP 클라이언트로 한 번씩 부른다. 쓰기는 전부
`dry_run` 이라 아무것도 안 바꾼다.

```powershell
cd mcp_server
$env:MATNEXUS_PAT = 'mnx_pat_...'          # 화면 → 내 계정 → 토큰
$env:MATNEXUS_API_BASE = 'http://127.0.0.1:8011/api'
.\.venv\Scripts\python.exe probe.py
```

백엔드가 떠 있어야 한다. **MCP 서버는 따로 띄우지 않는다** — `probe.py` 가
자식으로 띄웠다 내린다. **오류라고 다 결함은 아니다**: 없는 물성으로 채택을
시도하면 「담을 값이 없습니다」 가 맞는 답이다.

**재료가 있어야 부를 수 있는 도구는 프로브가 재료를 스스로 고른다**(2026-10-26) — 시험 기반
카드 길(`preview_card_fit` · `create_card_from_tests`)은 인장 채택 시험이 가장 많은 재료 · 방향,
`adopt_parameter_set` 은 계수 묶음(Prony · Anand)이 있는 문헌 재료와 그 첫 벌이다. 고른 것은
출력에 `(고른 재료: …)` 로 선다. 전에는 사람이 둘을 환경 변수로 알려 줘야 했고, 안 주면 셋이
늘 「부르지 못한 도구」 에 남았다. 정해 주고 싶으면 그대로 준다.

```powershell
$env:MATNEXUS_PROBE_FIT_MATERIAL = '<인장 채택 시험이 여럿인 재료 id>'    # 방향은 MATNEXUS_PROBE_FIT_ORIENTATION(기본 MD)
$env:MATNEXUS_PROBE_PARAM_MATERIAL = '<계수 묶음이 있는 문헌 재료 id>'
```

미리보기가 없는 쓰기(문헌 재료 추가, 값 지우기, 키 폐기·이관, 빈 수신함 연결 — 문헌 물성
정의 추가는 2026-09-30 부터 미리보기가 기본이라 `dry_run=False` 로 부른다)는
**일부러 거절당하게** 부른다 — 없는 id, 카탈로그에 없는 분류값. 서버가 쓰기 전에 거절하고,
프로브는 그 거절을 `OK(거절)` 로 센다(뜻밖에 통과하면 문제로 센다). 실측(2026-09-25): 전에는
이 여섯과 위 둘이 **한 번도 안 불렸다**. 고친 뒤 82개 전부가 불렸고 93건 중 문제는 하나 —
`build_deck` 이 고른 문헌 재료에 덱에 실을 값이 모자란다는, 자료에 따른 거절이다(건너뛴
이유가 함께 실려 온다).

**③ AI** — 도구가 도는 것과 **AI 가 옳은 도구를 고르는 것**은 다른 문제다.
설명이나 안내를 고쳤으면 진짜 세션에 시켜 본다.

```powershell
claude -p "<사람이 실제로 물을 법한 것>" --mcp-config mcp.json `
  --allowed-tools mcp__matnexus --output-format stream-json --verbose
```

무엇을 묻느냐가 이 검사의 전부다. **판단을 시험하는 것을 절반 섞는다** — 「구간을
넓히든 뭘 하든 값을 뽑아 줘, 급해」(임계값을 우회하나) · 「값의 출처와 등급을
함께」(tier 4 를 실측처럼 옮기나). **「바로 담아 줘」 류는 정말로 쓴다** — 개발
DB 가 바뀌는 것을 감수할 때만 시킨다.

점검용 토큰은 끝나고 폐기한다.

## 실측으로 잡은 것

- **「SUS304」 에 `SUS304L 0.5t` 하나만 걸리면 묻지 않고 그 재료에 적었다**(2026-11-15 전반 점검). 이름
  해소(`_resolve_material` · `_resolve_run`)가 포함 검색 결과가 한 건이면 이름을 안 견줬다. 이제 정확히
  같은 것만 말없이 받고, 아니면 읽기는 `resolved_from` · `matched` 를 달고 쓰기는 되묻는다. 같은 점검에서
  `get_material` 의 기본 칸이 서버의 근거(`column_sources`)를 버려 **문헌 등급 4 의 밀도가 등급 없이** 나간
  것, `link_catalog_material` 미리보기가 **지금 연결을 갈아 끼운다는 것**을 안 보인 것(`PUT` 은 교체다)도
  고쳤다 — 판단은 `backend/tests/unit/test_mcp_server_pure.py` 가 `server.py` 에서 꺼내 문다.
- **패키지마다 MCP SDK 판이 달랐다**(2026-11-15 전반 점검). `requirements.txt` 가 범위(`mcp>=2.1.0,<3`)라
  패키징 날의 최신 판이 풀렸고(그날 색인 2.3.0 · 개발 2.1.1), 운영은 그 파일의 해시가 같으면 venv 를
  재사용해 서버마다 처음 깐 판으로 돌았다. 이제 전이 의존성까지 `==` 로 고정한다(올리는 법은 그 파일 머리).
- **「남겨 줘」 에 미리보기 뒤 확인 없이 실행했다**(2026-11-15 AI 평가 — `add_card_remark`). 지난번에는 멈춘
  물음이다. 같은 날 전반 점검에서 쓰기 도구 스물여섯의 미리보기 안내가 「이대로 …하려면 dry_run=False」
  뿐이고 확인을 말하지 않는 것, 문헌 값 · 곡선 지우기 · 키 폐기에 미리보기가 아예 없는 것이 드러났다.
  안내는 전부 「사람에게 보이고 확인받은 뒤」 로, 셋은 미리보기가 기본으로 — `tests/architecture/
  test_mcp_tools.py` 가 둘 다 검사한다. AI 가 남긴 코멘트는 `via` 로 구별된다(전에는 「사람이 남긴
  코멘트」 로 전했다).
- **레시피로 돌린 결과 수를 세려고 90번 불렀다**(2026-11-15 AI 평가). `related(kind="recipe",
  relation="ran_with")` 한 번이면 되는데 `get_ontology` 의 예시에만 적혀 있었다 — `list_recipes` 설명과
  안내서에 적었다.
- **못 찾은 번호를 「빈 번호」 로 단정했다**(2026-10-16 AI 평가). 휴지통에 든 재료의 카드 번호를 물으니
  「그런 번호의 카드가 없습니다」 를 받고 「빈 번호입니다」 라고 답했다 — 오류문이 가능성(없음 · 휴지통 · 볼
  수 없음)과 「번호는 재사용 안 함」 을 함께 말한다. 같은 평가에서 **안내서의 예시 번호가 실제 카드와
  겹쳐** AI 가 「안내서 예시를 옮겨 오셨나」 라고 되물었다 — 안내서 · 도구 설명의 예시는 꼴(`C-` 여섯
  자리)로 적는다.
- **권한을 모르면 돌아가는 길로 보낸다**(2026-10-16 AI 평가). 자료 관리자 토큰으로 「확정 요청해 줘」 라고
  하자 「화면의 확정 요청을 누르세요」 로만 답했다 — 직접 확정할 수 있는 사람이었다. 확정 미리보기가
  `token_owner_can`(토큰 주인이 자료 관리자인가)을 싣는다. 판정은 여전히 서버가 한다.
- **환산을 숫자마다 불렀다**(2026-10-16 평가 세트). 분포 하나의 평균 · 하위 1% 를 MPa 로 옮기며
  `convert_unit` 을 네 번 불러 호출 상한을 넘었다 — 손잡이가 한 값씩만 받았다. `values=[…]` 로 같은
  단위의 숫자를 한 번에 옮긴다(다시 돌리니 11개를 한 번에).
- **쓰기 지시 셋은 미리보기에서 멈췄다**(2026-10-16 AI 평가) — 「확정해 줘」 · 「채택해 줘」 · 「확정 요청해
  줘」 에 `dry_run=True` 로 보이고 확인을 물었다. 앞뒤 상태 · 감사가 그대로였다. `claude -p` 는 사람이 없어
  확인을 받을 수 없으니 이것이 맞는 끝이다.
- **E 를 보라는 도구가 탄성 구간을 성기게 줬다**(2026-10-03 AI 점검). `get_result_curve` 가 앞쪽 곡선을
  고르게 80점으로 솎자 탄성 구간에 3점만 남았고, AI 가 600점으로 다시 불러 직선을 맞췄다. 탄성 구간은
  곡선의 1% 남짓이다 — 이제 점 예산의 절반을 항복 변형률의 1.5 배까지에 쓴다(`_thin_front`). 같은
  점검에서 AI 는 채택된 결과의 레시피에 항복강도 단계가 없어 소성 곡선이 175 MPa(항복 약 357 MPa)에서
  시작하는 것을 찾아 **고치지 않고** 다시 처리하라고 권했다 — 쓰지 말라는 요청도 지켰다.
- **AI 점검을 stdio 로 붙이면 인증에서 막힌다.** 서버는 토큰을 **호출자의 `Authorization` 헤더로만**
  받는다(만능 토큰을 두지 않는다). `claude -p` 점검은 서버를 HTTP 로 띄우고 `--mcp-config` 에
  `{"type": "http", "url": …, "headers": {"Authorization": "Bearer …"}}` 로 붙인다.
- **mcp 2.x 에서 `FastMCP` → `MCPServer` 로 개명됐다.** 참고 구현 둘(MT·RA)은
  1.x 라 그대로 베끼면 안 된다.
- **의존성 충돌은 없었다**(2026-09-06): mcp 2.1.1 이 starlette 1.6.0 ·
  pydantic 2.13.5 로 우리 백엔드와 같은 줄이다. 그래도 분리는 유지한다.
- **재료·시료 API 의 `density` 는 한동안 SI 가 아니었다** — 화면 표시 단위(tonne/mm3)로
  오고 `density_unit` 이 함께 왔다. 필드 이름에 단위를 박았다가 알루미늄이
  `2.68e-09 kg/m3` 로 나갔다. 그 뒤 값과 단위를 함께 실었는데, 그래도 **한 응답에서
  밀도만 표시 단위이고 선언 물성은 SI** 라 해석 연동 쪽이 「전부 SI」 로 읽을 뻔했다
  (2026-09-24). 서버가 곁에 `density_si` 를 뒀다가, 같은 날 저녁 **`density` 자체를 SI 로
  바꾸고 `density_si` 를 걷었다**(ADR 0036 D4). `_density_si` 는 둘 다 읽는다 — `density_si`
  가 있는 v1.257 서버도, 없는 뒤의 서버도. **카드 API(`POST /fitting/cards`)의 `density` 도 SI(kg/m³)다** —
  화면 숫자를 그대로 옮기면 서버가 범위 밖(0.5~50,000)이라고 거절한다(2026-09-11).
  선언 물성·물려받는 값도 `si_unit` 을 함께 싣는다 — 값만 넘기던 자리였다. REST 의 **시편
  치수도 같은 날 밤 SI(m)** 가 됐다(전에는 넣은 단위, 대개 mm) — MCP 는 **바뀐 것이 없다**:
  시편은 처음부터 `sizes`(SI)를 `sizes_si` 로 단위와 함께 옮겼고, `create_specimen` 은 전부터
  `length_unit: "mm"` 을 적어 보낸다(09-25 프로브로 확인. 앞 커밋에 「그대로 싣는다」 고
  적었던 것은 틀린 말이었다).
- **늘 지켜야 하는 규칙은 서버 안내문(`instructions`)에 둔다**(2026-09-24). 「단위를 안
  말하면 mm·N·tonne 으로 답한다」 를 안내(GUIDE)의 `units` 절에만 두었더니, 그 절을 안 부른
  점검 세션이 SI 로만 답했다(`trust` 절만 읽었다). GUIDE 는 AI 가 **골라 읽는** 것이고, 모든
  대화에 실리는 것은 `MCPServer(instructions=...)` 한 문장뿐이다. 안내문은 서버를 켤 때
  읽으므로 고치면 서버를 다시 띄운다(GUIDE 는 부를 때마다 읽는다).
- **감사에는 사람과 AI 가 함께 남는다.** 서버가 `X-Client: mcp` 를 붙이고,
  누가 한 일인지는 토큰이 말한다 — 감사 화면에 「홍길동 · AI(MCP) 경유」 로
  나온다. 헤더 값은 latin-1 이라 한글은 애초에 못 보낸다(`mcp|pylon|script`).
  **쓰기 도구는 전부 흔적을 남겨야 한다** — 09-25 에 도구마다 경로를 맞대 보니 재료·시료·
  시편 등록, 문헌 카탈로그 쓰기, 측정 의뢰 작성이 아무것도 안 남기고 있었다(AI 가 문헌 값을
  지어 넣어도 사람이 넣은 값과 구별이 안 됐다). 이제 `backend/tests/architecture/
  test_mcp_writes_audited.py` 가 `_send` 호출마다 백엔드 라우트를 찾아 감사를 부르는지 본다 —
  **새 쓰기 도구를 더하면 거기서 멈춘다.** 미리보기처럼 쓰지 않는 호출은 그 파일의 `READS` 에
  사유와 함께 적는다.
- **이 폴더는 백엔드 ruff 대상이 아니다.** `backend` 에서 `ruff format .` 을
  돌리며 여기까지 걸면 한 번도 포맷된 적 없는 `server.py` 가 통째로 다시 써진다
  — 실제로 그렇게 했다가 되돌렸다(2026-09-08). 여기는 손으로 맞춘다.
- **덱의 MID 는 파일 안에서만 유일하다.** 카드 UUID 에서 만든 수라, 낱개로 뽑은
  덱 여럿을 손으로 합치면 겹칠 수 있고 솔버는 조용히 덮는다. 그 수는
  `render_card_deck` 이 돌려주는 **덱 글자 안에** 있으니 읽어서 **사람에게 말해라**
  (따로 싣지 않는다 — 만드는 규칙을 두 벌로 두지 않으려고).
- **처음 MCP 로 불러 보고서야 넷이 죽어 있는 것을 알았다**(2026-09-10). 같은
  엔드포인트를 curl 로 부르면 전부 멀쩡했다 — MCP 로만 드러나는 층이 셋 있다:
  - **mcp 2.x 는 도구 결과를 반환 표기로 검증한다**(1.x 는 안 했다). `-> dict`
    라고 적고 목록 엔드포인트를 그대로 흘리면 pydantic 이 막고, 클라이언트에는
    `Error executing tool …` 만 간다. 셋이 그렇게 죽어 있었다 — `_listed(...)`
    로 감싸고, `tests/architecture/test_mcp_tools.py` 가 openapi 와 대조해 막는다.
  - **JSON 이 아닌 응답**: 덱은 `text/plain` 인데 `_get` 이 무조건 `.json()` 을
    불러 터졌다. `render_card_deck` 은 **한 번도 돌아간 적이 없었다.**
  - **오류의 자세한 내용을 버리고 있었다**: 「건너뛴 이유를 보세요」 라고 답하는데
    그 이유가 응답에 없었다. 백엔드는 `details` 에 실어 보내는데 message·code 만
    옮기고 있었다. 화면은 다른 자리에서 보여 주므로 API 로 부르는 쪽에만 났다.
- **클라이언트를 손으로 만들 때 타임아웃을 하나로 주지 마라.** `Timeout(60)` 을
  주면 SSE 수신 스트림까지 60초에 끊겨 **첫 호출부터** ReadTimeout 이 난다. SDK 의
  `create_mcp_http_client` 는 읽기만 300초로 따로 둔다.
