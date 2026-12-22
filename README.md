# Flipside backend

모바일 앱과 웹이 사용하는 FastAPI 서버입니다. 이 저장소는 HTTP API, 인증, 데이터 접근, 파일 처리, AI 서비스 연동을 담당합니다. AI 모델 학습과 추론 구현은 별도 폴더 또는 서비스에서 관리합니다.

## 코드 경계

```text
app/
├── main.py             # 앱 생성, 연결 수명주기, 상태 확인
├── api/
│   ├── deps.py         # 요청에서 공통 연결을 꺼내는 의존성
│   └── v1/             # 버전별 HTTP 라우터
├── schemas/            # 요청과 응답의 데이터 계약
├── services/           # 기능별 서버 워크플로 조합
├── repositories/       # PostgreSQL 조회 및 저장
├── clients/            # 외부 AI 서비스, 오브젝트 스토리지, Redis 작업 큐
├── workers/            # 별도 프로세스로 실행하는 비동기 작업 워커
├── db/                 # SQLAlchemy 기반 및 세션
└── core/               # 환경 설정, 공통 오류, 인증 보안
```

라우터는 HTTP 입력·출력을 처리하고, 서비스는 DB·Redis·외부 AI 호출을 조합합니다. SQL 쿼리는 `repositories/`에 둡니다. PostgreSQL이 원본 서비스 데이터의 저장소이며, 관계 분석의 임베딩과 유사도 검색은 **같은 PostgreSQL의 pgvector 확장**을 사용합니다. 대화 기억 워커는 AI의 bge-m3 기본 설정에 맞춰 1024차원 벡터를 저장합니다.

`app/main.py`는 설정된 PostgreSQL 연결 풀, Redis 클라이언트, 외부 AI HTTP 클라이언트, 오브젝트 스토리지 클라이언트를 앱 시작 시 만들고 종료 시 닫습니다. 설정이 없는 연결은 만들지 않으므로 로컬에서 API 골격을 단독 실행할 수 있습니다.

## 음성 분석 비동기 처리

음성 분석은 몇 분이 걸리므로 API가 바로 처리하지 않고 워커에 넘깁니다.

```text
앱 → POST /api/v1/voice/analyses  (file, customer_id, kind, title, occurred_at)
       폼 값과 고객 확인 → 녹음을 OCI Object Storage(S3 호환)에 저장
       → interactions 행과 voice_analysis_jobs 행(queued)을 한 트랜잭션으로 생성
       → Redis 큐에 job_id 등록 → 202 (job_id, interaction_id)
워커 → 큐에서 job_id를 꺼냄(processing) → 녹음 다운로드 → ai POST voice/analyze 호출
       → 성공: succeeded + result 저장, 대화 기억 처리 큐에 등록 / 실패: failed + error_code / 일시 오류: 지연 후 재시도
앱 → GET /api/v1/voice/analyses?page=1&size=20&customer_id=  (본인 분석 이력 목록, 최신순)
앱 → GET /api/v1/voice/analyses/{job_id}  (본인 작업만 조회)
```

- **분석 이력 목록**(`GET /api/v1/voice/analyses`): 로그인 사용자 본인의 작업만 작업 등록 시각(`create_at`) 최신순으로 돌려줍니다. 같은 시각이면 `job_id` 역순입니다. 쿼리는 `page`(1부터, 최대 10000, 기본 1), `size`(1~100, 기본 20), `customer_id`(선택)입니다. 응답은 `items`, `page`, `size`, `total`, `has_next`입니다. 각 항목에는 `job_id`와 대화 정보(`interaction_id`, `customer_id`, `customer_name`, `customer_company`, `kind`, `title`, `occurred_at`), 처리 상태(`status`, `error_code`, `error_message`, `finished_at`)가 들어가며, 대화록(`result`)은 넣지 않으므로 `job_id`로 상세 조회 API를 부릅니다. 처리 중·실패 작업도 목록에 나옵니다. 대화 정보가 없는 예전 작업은 대화 정보가 모두 `null`이고, `customer_id`로 거르면 나오지 않습니다. 본인 고객이 아닌 `customer_id`는 없는 고객과 같이 `404 CUSTOMER_NOT_FOUND`입니다.

- **작업 상태와 결과**는 PostgreSQL `voice_analysis_jobs` 테이블이 원본입니다. Redis에는 job_id만 들어갑니다.
- **대화(`interactions`)**: 녹음 1건은 고객 1명과의 대화 1건입니다. `voice_analysis_jobs`는 처리 상태만 담고, 어떤 고객과의 어떤 대화인지는 `interactions` 테이블(`id` UUID, `customer_id`, `owner_user_id`, `kind`, `title`, `occurred_at`)에 둡니다. 작업은 `voice_analysis_jobs.interaction_id`로 대화를 가리킵니다. 이 테이블이 생기기 전에 만든 작업은 `interaction_id`가 `NULL`이고, 조회 응답의 `interaction_id`, `customer_id`, `kind`, `title`, `occurred_at`도 `null`입니다.
- **업로드 폼 값**: `file` 외에 아래 값을 multipart form 필드로 받습니다. 선택 항목은 빼거나 빈 값으로 보내면 기본값을 씁니다.

  | 필드 | 필수 | 기본값 | 설명 |
  | --- | --- | --- | --- |
  | `customer_id` | 필수 | 없음 | 본인이 등록한 고객의 id(정수) |
  | `kind` | 선택 | `meeting` | `meeting`(대면 미팅) 또는 `call`(통화) |
  | `title` | 선택 | 업로드 파일명에서 확장자를 뺀 것 | 200자까지. 앞뒤 공백은 뗍니다 |
  | `occurred_at` | 선택 | 업로드 시각 | 대화가 있었던 시각. ISO 8601이고 시간대가 있어야 합니다. 예: `2026-11-20T14:00:00+09:00`, `2026-11-20T05:00:00Z`. UTC로 바꿔 저장합니다 |

- **⚠️ 기존 요청과 호환되지 않음**: `customer_id`가 필수라서 `file`만 보내던 기존 요청은 `400 INVALID_REQUEST`가 됩니다. 프런트는 나중에 맞추기로 한 의도한 동작입니다.
- **업로드 검증**: 폼 값과 고객은 녹음을 저장소에 올리기 전에 확인하므로, 거절된 요청은 파일도 행도 남기지 않습니다. 폼 값이 틀리면(`customer_id` 없음·정수 아님, `kind`가 다른 값, `title` 200자 초과, `occurred_at` 형식 오류·시간대 없음) `400 INVALID_REQUEST`이고 `message`에 어느 값이 틀렸는지 나옵니다. 없는 고객 id와 다른 사용자의 고객 id는 똑같이 `404 CUSTOMER_NOT_FOUND`입니다.
- **삭제**: 고객을 삭제하면 그 고객의 대화도 함께 삭제되고, 작업 행은 남되 `interaction_id`가 `NULL`이 됩니다.
- **ai로 보내는 값**: 워커가 ai `voice/analyze`로 보내는 값(`file`, `voiceprint`)은 그대로입니다. 대화 정보는 보내지 않습니다.
- **Redis 키** (`flipside:voice-analysis:*`): `pending`(대기 목록), `processing`(처리 중), `delayed`(재시도 대기, sorted set). 처리가 끝나면 키에서 빠지므로 만료(TTL)를 두지 않습니다. 워커는 시작할 때 `processing`에 남은 작업을 되돌리고, DB에서 끝나지 않은 작업 중 Redis에 없는 작업을 다시 넣습니다.
- **재시도**: ai 429, 502, 503(`*_NOT_CONFIGURED` 제외), 504, 연결 실패, 저장소 오류. 최대 `VOICE_ANALYSIS_MAX_ATTEMPTS`회, 간격은 ai가 준 `Retry-After`(초)를 우선하고 없으면 `VOICE_ANALYSIS_RETRY_BASE_SECONDS × 2^(시도-1)`입니다. ai 호출 timeout은 재시도하지 않습니다.
- **분석 중 거절**: ai는 분석을 한 번에 하나만 합니다. 다른 분석 중이라 `503 VOICE_BUSY`로 거절하면(예: 워커 재시작 직후 같은 작업을 다시 보낸 경우) 시도 횟수에 넣지 않고 `Retry-After`(보통 60초) 뒤에 다시 보냅니다. 첫 처리 시작부터 `VOICE_ANALYSIS_BUSY_MAX_WAIT_SECONDS`(기본 3600초)가 지나도 계속 거절되면 `VOICE_BUSY`로 실패 처리합니다.
- **녹음 길이**: 길이 제한은 ai가 판단합니다. 60분을 넘는 녹음은 ai가 `400 AUDIO_TOO_LONG`으로 거절하고, 재시도 없이 "녹음이 60분을 넘어 분석할 수 없습니다."로 실패 처리합니다.
- **화자 이름**: ai가 정한 이름을 그대로 저장합니다. "나"는 `me`, 나머지는 처음 말한 순서대로 `A`, `B`, `C`…(26명 넘으면 `AA`, `AB`…)입니다. 목소리 미등록 등으로 "나"를 찾지 못하면 모두 `A`부터 붙고 role은 `unknown`입니다.
- **파일 크기**: 녹음은 `VOICE_RECORDING_MAX_BYTES`(기본 1GB)까지 받습니다. 길이 제한은 ai가 하므로 이 값은 서버 보호용 상한입니다. 60분 기준 m4a는 약 60MB, 44.1kHz 스테레오 WAV는 약 635MB, 48kHz 24bit 스테레오는 약 1GB입니다. API 앞단의 nginx 업로드 크기 제한(`deploy/nginx/flipside.conf`의 `client_max_body_size`)도 이 값에 맞춰야 합니다. 업로드 파일은 API 서버의 임시 디스크와 워커의 임시 파일에 한 번씩 저장되므로 서버 디스크 여유도 필요합니다.
- **녹음 원본**은 `voice-recordings/{user_id}/{job_id}.{확장자}`에 저장하고 분석 후에도 보관합니다.
- **timeout**: 분석은 `AI_ANALYZE_TIMEOUT_SECONDS`(기본 1800), 목소리 등록은 `AI_ENROLL_TIMEOUT_SECONDS`(기본 120)를 씁니다. 다른 AI 호출은 `AI_SERVICE_TIMEOUT_SECONDS`(30)를 그대로 씁니다.
- **목소리 등록**(`POST /api/v1/voice/enroll`)은 동기 호출입니다. ai가 돌려준 `engine`과 256차원 `vector`를 `voiceprints` 테이블에 사용자당 하나 저장하고(JSONB. 벡터 비교는 ai가 하므로 pgvector를 쓰지 않음), 분석할 때 `voiceprint` form 필드로 함께 보냅니다.

워커 실행 (동시 실행 수 1, 컨테이너도 하나만 띄웁니다):

```bash
python -m app.workers.voice_analysis
```

## 대화 기억 처리 큐 (memory ingest)

음성 워커는 분석 결과와 `memory_ingest_jobs`의 대기 행을 같은 트랜잭션에 저장한 뒤 Redis에 작업 UUID를 넣습니다. 기억 워커는 성공한 음성 분석의 대화록과 대화 메타데이터를 읽고, 대화 UUID(`interactions.id`)와 발화 순번으로 근거 ID를 만듭니다.

`AI_SERVICE_URL`은 음성 워커와 같은 AI API 기본 주소를 사용합니다(예: `http://ai:8000/api/v1/`). 기억 워커는 `memory/chunks`로 발화 청크와 벡터를 받고, `memory/extract`로 이번 대화에서 추가되거나 변경된 사람과 정보를 받습니다. AI 서비스의 추출 제공자와 1024차원 임베딩 모델이 준비되어 있어야 합니다.

- 기억의 범위는 `interactions.customer_id`입니다. 이름이 같은 회사라도 다른 고객 레코드의 기억은 섞이지 않습니다. 같은 고객의 대기 작업은 대화 시각 순으로 처리하며, 먼저 처리한 사람과 정보, 대화 목록을 다음 추출 요청에 전달합니다.
- `memory_conversations`에 작업별 추출·임베딩 모델을 기록합니다. `memory_people`과 `memory_facts`에는 AI가 준 ID로 사람과 정보를 추가하거나 갱신합니다. `memory_chunks`에는 원문, 임베딩 입력문, 시간 범위, 발화 ID, `vector(1024)`를 저장합니다. 작업 행의 `interaction_id`로 원래 대화를 찾을 수 있습니다.
- 같은 트랜잭션에서 추출 결과를 `customer_memories`(사용자+고객사별 기억)에도 ID 기준으로 합칩니다. 캘린더, 다음 행동, 관계도 API가 이 표를 읽습니다.
- 저장과 `succeeded` 상태 변경은 한 트랜잭션이며, 커밋 이후 Redis에서 작업을 제거합니다. 중복으로 도착한 완료 작업은 건너뜁니다. PostgreSQL 세션 잠금으로 한 소비자만 처리합니다.
- Redis 큐 `flipside:memory-ingest`의 `pending`, `processing`, `delayed`에는 작업 UUID만 들어갑니다. 워커는 시작 및 실행 중에 끊긴 처리와 Redis에서 누락된 대기 행을 복구합니다. 실행 중 중단된 작업은 같은 시도 번호로 다시 실행합니다.
- AI 연결 실패, 타임아웃, 429, 5xx는 최대 `MEMORY_INGEST_MAX_ATTEMPTS`회(기본 3회) 처리합니다. `Retry-After`가 있으면 우선 적용하고, 기본 간격은 `MEMORY_INGEST_RETRY_BASE_SECONDS × 2^(시도-1)`(기본 30초부터)입니다. 재시도 시각은 `retry_at`에도 저장합니다. 설정 누락이나 잘못된 대화록·응답은 `failed`와 오류 코드로 기록합니다.

PostgreSQL과 Redis를 설정한 환경에서 마이그레이션을 적용하고 기억 워커를 별도 프로세스로 실행합니다.

```bash
alembic upgrade head
python -m app.workers.memory_ingest
```

PostgreSQL에서 작업 상태와 저장 결과를 확인할 수 있습니다. 아래 쿼리는 최근 작업 20건의 결과를 표시합니다.

```sql
SELECT j.id, j.voice_job_id, j.interaction_id, j.status, j.attempts,
       j.retry_at, j.error_code, j.started_at, j.finished_at,
       c.extraction_model, c.embedding_model,
       (SELECT count(*) FROM memory_people p WHERE p.source_job_id = j.id) AS new_people,
       (SELECT count(*) FROM memory_facts f WHERE f.source_job_id = j.id) AS new_facts,
       (SELECT count(*) FROM memory_chunks k WHERE k.job_id = j.id) AS chunks,
       (SELECT vector_dims(k.vector) FROM memory_chunks k WHERE k.job_id = j.id LIMIT 1) AS vector_dims
FROM memory_ingest_jobs j
LEFT JOIN memory_conversations c ON c.job_id = j.id
ORDER BY j.create_at DESC
LIMIT 20;
```

`new_people`과 `new_facts`는 해당 작업에서 처음 생긴 항목 수입니다. 이전 대화에서 생긴 항목의 변경 내용은 기존 행의 `data`에 반영됩니다. 통합 테스트를 실행하려면 마이그레이션을 적용한 별도 테스트 DB와 Redis를 `MEMORY_TEST_DATABASE_URL`, `MEMORY_TEST_REDIS_URL`로 지정하고 `python -m pytest tests/workers/test_memory_ingest.py`를 실행합니다.

## 이미지 업로드

명함 사진처럼 사용자가 올리는 이미지를 저장합니다. 이미지는 특정 화면에 묶이지 않은 독립 리소스이고, 앱은 돌려받은 `image_id`를 자기 데이터(예: 고객)에 저장해 둡니다.

```text
앱 → POST /api/v1/images (multipart file)
       크기·형식 확인 → OCI Object Storage 저장 → images 행 생성 → 201 (image_id, url)
앱 → GET /api/v1/images/{image_id}     (본인 것만) → 새 서명 URL
앱 → DELETE /api/v1/images/{image_id}  (본인 것만) → 저장소 파일 삭제 후 행 삭제
```

- **형식**: JPEG, PNG, WebP만 받습니다. 요청의 Content-Type이 아니라 파일 앞부분 바이트로 판별하고, 판별한 형식을 저장합니다. 그 외는 `415 INVALID_IMAGE`입니다. 서버는 크기를 줄이거나 형식을 바꾸지 않으므로, HEIC 같은 형식은 앱이 JPEG로 바꿔서 보내야 합니다.
- **크기**: `IMAGE_MAX_BYTES`(기본 10MB)까지 받습니다. 넘으면 `413 PAYLOAD_TOO_LARGE`입니다. 요청 본문이 이 값(+multipart 여유 64KB)을 넘으면 로그인 확인이나 파일 저장보다 먼저 거절하므로, 크기가 큰 요청은 토큰이 없어도 `401`이 아니라 `413`을 받습니다. `Content-Length`가 없는 chunked 요청도 받은 바이트를 세어 같은 기준으로 끊습니다.
- **보기**: 버킷은 비공개입니다. 응답의 `url`은 `IMAGE_URL_EXPIRE_SECONDS`(기본 3600초) 동안만 열리는 서명 URL이라 토큰 없이 `<img src>`에 바로 쓸 수 있습니다. `url_expires_at`이 지나면 `GET`으로 다시 받습니다. URL을 아는 사람은 만료 전까지 볼 수 있으므로 오래 저장하거나 공유하지 않습니다.
- **저장 위치**: `images/{user_id}/{image_id}.{jpg|png|webp}`
- **바꾸기**: ① 새 이미지를 올리고 ② 새 `image_id`를 앱 데이터(예: 고객)에 저장한 뒤 ③ 저장이 성공하면 이전 `image_id`를 삭제합니다. 이전 이미지를 먼저 지우면 ②가 실패했을 때 앱 데이터가 이미 지워진 이미지를 가리키게 됩니다.
- **삭제 순서**: 저장소 파일을 먼저 지우고 행을 지웁니다. 저장소 오류면 `503`을 돌려주고 행이 남으므로 다시 시도할 수 있습니다.


## 대화 기억 연동 설정

대화 기억 기능을 붙이기 전에 필요한 설정만 먼저 들어 있습니다. ai를 실제로 호출하는 코드는 아직 없으므로 아래 두 환경 변수는 지금은 어디에서도 읽지 않습니다.

| 환경 변수 | 기본값 | 쓰일 곳 |
| --- | --- | --- |
| `AI_EXTRACT_TIMEOUT_SECONDS` | 540 | ai `POST /memory/extract` 호출 |
| `AI_ASK_TIMEOUT_SECONDS` | 300 | ai `/ask` 호출 ("누적된 대화에 물어보세요" 입력창의 질문 API. ai에는 아직 없음) |

- **540초인 이유**: ai는 `/memory/extract`에서 LLM을 최대 2번 부르고, ai 안에서 최대 약 480초로 제한합니다. backend가 그보다 먼저 연결을 끊어도 ai는 계속 실행돼 비용만 나가므로, backend는 ai의 제한보다 길게 기다립니다. 이 값을 480 아래로 낮추지 않습니다.
- **호출별 timeout**: `AIServiceClient.post_json`과 `post_multipart`는 `timeout` 인자를 받습니다. 넘기지 않으면 `AI_SERVICE_TIMEOUT_SECONDS`(30)를 씁니다.
- **프록시**: API 앞단에 프록시(nginx 등)가 있으면 프록시의 응답 대기 시간(`proxy_read_timeout` 등)도 이 값들보다 길어야 합니다. 짧으면 프록시가 먼저 끊습니다.

### pgvector 확장과 배포

대화 기억 검색은 같은 PostgreSQL의 pgvector를 씁니다. 마이그레이션 `e5b8d3c1f627`이 `CREATE EXTENSION IF NOT EXISTS vector`를 실행합니다(PostgreSQL일 때만). 벡터 컬럼과 테이블은 아직 만들지 않습니다. downgrade는 확장을 지우지 않습니다.

배포할 때 `alembic upgrade head`가 자동으로 실행되므로, **이 마이그레이션이 처음 배포되기 전에 서버 DB가 준비돼 있어야 합니다.** 준비가 안 돼 있으면 다음과 같이 됩니다.

| 서버 DB 상태 | 오류 메시지 |
| --- | --- |
| DB 서버에 pgvector가 설치돼 있지 않음 | `extension "vector" is not available` |
| 설치는 돼 있지만 `POSTGRES_USER` 계정에 확장을 만들 권한이 없음 | `permission denied to create extension "vector"` |

- 두 경우 모두 배포의 `alembic upgrade head` 단계에서 멈추고 GitHub Actions의 deploy 작업이 실패합니다.
- 컨테이너는 교체되지 않아 **이전 버전의 서버와 워커가 그대로 계속 동작합니다.**
- 마이그레이션은 하나의 트랜잭션으로 실행되므로, 같은 배포에 함께 들어 있던 다른 마이그레이션도 전부 되돌려집니다. DB는 배포 전 상태 그대로입니다.
- 문제를 해결하기 전까지는 **이후의 모든 배포가 같은 자리에서 실패합니다.**
- 새 이미지는 이미 서버에 내려받아진 상태입니다. 이때 서버에서 직접 `docker compose up -d`를 실행하면 마이그레이션이 적용되지 않은 채 새 버전이 뜨므로 실행하지 않습니다.

해결 방법:

1. DB 서버에 pgvector를 설치합니다. 패키지로 설치한 PostgreSQL은 버전에 맞는 `postgresql-<버전>-pgvector` 패키지를, Docker는 `pgvector/pgvector:pg<버전>` 이미지를 씁니다.
2. superuser로 서비스 DB에 접속해 한 번 실행합니다.

   ```sql
   CREATE EXTENSION IF NOT EXISTS vector;
   ```

3. GitHub Actions에서 deploy 작업을 다시 실행합니다.

확장이 이미 만들어져 있으면 마이그레이션은 아무 일도 하지 않고 통과하므로, `POSTGRES_USER` 계정에 superuser 권한을 줄 필요는 없습니다. 준비 여부는 `SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';`로 확인합니다.


## 고객

고객 1건은 사용자가 만나는 상대 회사의 담당자 1명입니다. 화면에는 "노바테크 / IT·솔루션 · 김민준 사업개발팀 부장"처럼 나옵니다. 녹음 업로드가 받을 `customer_id`가 이 테이블의 `id`를 가리킵니다.

```text
앱 → POST  /api/v1/customers                → customers 행 생성 → 201 (customer_id)
앱 → GET   /api/v1/customers                → 본인이 등록한 고객 전체, 최근 등록 순
앱 → GET   /api/v1/customers/{customer_id}  (본인 것만)
앱 → PATCH /api/v1/customers/{customer_id}  (본인 것만) → 보낸 항목만 수정
앱 → DELETE /api/v1/customers/{customer_id} (본인 것만) → 고객과 거래 이력 삭제
앱 → POST  /api/v1/customers/import         → 최대 1,000명을 한 번에 저장 → 추가된 고객 + 건너뛴 줄과 이유
앱 → GET/POST /api/v1/customers/{customer_id}/deals (본인 것만) → 수주·실패 이력 조회·추가
```

- **id**: 사용자 id는 UUID지만 고객 id(`customer_id`)는 자동 증가 정수입니다.
- **항목**: `company_name`(필수, 100자), `industry`(100자), `name`(필수, 50자), `department`(100자), `title`(50자), `phone`(30자, 숫자·`+`·`-`·공백·괄호), `email`(320자, 이메일 형식). 앞뒤 공백은 떼고 저장합니다. 선택 항목은 빼거나 `null`, 빈 문자열로 보내면 `null`로 저장합니다.
- **관계 단계** `stage`: 코드로 저장합니다. `relationship`(관계 형성, 기본값) · `proposal`(제안 검토) · `negotiation`(협상 중). 한글 이름은 화면이 붙입니다.
- **추가 정보** `extra`: 엑셀에서 Flipside 항목에 맞지 않는 열을 `{열 이름: 값}`으로 보관합니다(최대 50개, 이름 100자, 값 1,000자). 기본값은 `{}`입니다. 앞뒤 공백을 떼면 같아지는 이름(`"지역"`과 `" 지역 "`)이 함께 오면 `422`입니다.
- **글자 제한**: 모든 글자 항목에 NUL 문자(`\u0000`)는 넣을 수 없습니다(`422`, 가져오기에서는 그 줄만 건너뜀).
- **수정**: 본문에 넣은 항목만 바뀝니다. 선택 항목은 `null`이나 빈 문자열을 보내 비울 수 있고, 필수 항목·`stage`·`extra`에 `null`이나 빈 값을 보내면 `422`입니다. `extra`는 보낸 값으로 통째로 바뀌므로, `{}`를 보내면 추가 정보가 모두 지워집니다.
- **소유자**: 로그인한 사용자가 등록한 고객만 다룹니다. 없는 id와 다른 사용자의 고객 id는 똑같이 `404 CUSTOMER_NOT_FOUND`입니다. 사용자를 삭제하면 그 사용자의 고객도 함께 삭제됩니다.
- **목록**: 한 번에 전부 돌려줍니다. 검색, 페이지 나누기는 아직 없습니다.
- **삭제**: 고객을 지우면 그 고객의 거래 이력도 함께 지워집니다.
- **가져오기** (`POST /customers/import`, 본문 `{"customers": [...]}`, 1~1,000줄): 줄 하나의 모양은 등록과 같고, 거래가 있으면 `deal: {outcome, amount, reason, closed_on}`을 붙입니다. 줄마다 검사해 문제 있는 줄만 건너뛰고, 응답의 `skipped`에 그 줄의 위치(`index`, 0부터)와 이유를 줍니다. 이미 내 고객이거나(같은 회사·담당자, 둘 다 이메일이 있으면 이메일까지 같을 때) 앞줄과 겹치면 건너뜁니다. 회사·담당자를 비교할 때는 공백을 모두 떼고 대소문자를 무시합니다(`A B`와 `ab`는 같음). 남은 줄은 한 번에 저장합니다. 단, `customers`의 모든 줄은 객체여야 합니다. `null`이나 문자열이 섞이면 줄마다 검사하기 전에 요청 전체가 `422`입니다.
- **거래 이력** (`customer_deals`): `outcome`은 `won`(수주) 또는 `lost`(실패), `amount`는 **원 단위** 정수(화면은 만 원으로 표시), `reason`(500자), `closed_on`(날짜). 최근 등록 순으로 돌려줍니다.


## 관리자 API

첫 단계는 Flipside 운영자의 회사 등록·소속 배정과 회사 관리자의 자사 구성원 조회입니다.
`alembic upgrade head`를 적용한 뒤 운영 DB에서 본인이 확인한 기존 사용자 UUID에 최초 운영 권한을 지정합니다.

```sql
UPDATE users
SET is_platform_admin = TRUE
WHERE id = '<확인한 운영자 UUID>' AND is_active;
```

관리자 API는 `Authorization: Bearer <access_token>`이 필요합니다. 성공 응답은
`{"success":true,"code":"SUCCESS","message":"요청이 성공적으로 처리되었습니다.","data":...}` 형식입니다.
오류 응답은 `success: false`, `data: null`과 아래 오류 코드 및 메시지를 반환합니다.

### 회사 등록

| 속성 | 값 |
| --- | --- |
| end point | /api/v1/admin/companies |
| 메서드 | POST |
| 권한 | 활성 Flipside 운영자 |
| 비고 | 회사는 UUID로 식별하며 같은 이름을 허용합니다. |
| 스토리 | 비어 있음 |

**Request**

```json
{"name":"노바테크"}
```

**Response 201의 data**

```json
{"id":"00000000-0000-4000-8000-000000000001","name":"노바테크"}
```

### 회사 소속 및 관리자 권한 지정

| 속성 | 값 |
| --- | --- |
| end point | /api/v1/admin/companies/{company_id}/members/{user_id} |
| 메서드 | PUT |
| 권한 | 활성 Flipside 운영자 |
| 비고 | 동일한 입력을 반복하면 기존 소속과 권한을 반환합니다. |
| 스토리 | 비어 있음 |

**Request**

`PUT /api/v1/admin/companies/00000000-0000-4000-8000-000000000001/members/00000000-0000-4000-8000-000000000002`

```json
{"is_company_admin":true}
```

**Response 200의 data**

```json
{
  "id":"00000000-0000-4000-8000-000000000002",
  "email":"manager@example.com",
  "nickname":"관리자",
  "company_id":"00000000-0000-4000-8000-000000000001",
  "team_id":null,
  "is_company_admin":true,
  "is_active":true
}
```

같은 회사에 `false`를 보내면 관리자 권한을 해제합니다. 다른 회사로 옮기면 기존 팀 소속을
해제합니다. 기존 미배정 계정에 회사를 처음 배정할 때는 기존 팀 ID를 유지합니다.
팀 공유는 같은 팀 ID와 같은 회사 소속을 가진 계정 간에 동작하며, 두 계정이 모두 회사
미배정인 경우에도 기존 팀 공유가 동작합니다. 기존 팀을 회사에 배정할 때 해당 팀의
확인된 계정을 함께 배정해야 구성원 사이의 공유를 계속 볼 수 있습니다. 가입 시 입력한
회사명은 표시용으로 유지합니다. 실제 소속·권한 변경과 회사 등록은
`admin_audit_events`에 수행자와 변경 내용을 기록합니다.

### 자사 구성원 조회

| 속성 | 값 |
| --- | --- |
| end point | /api/v1/company-admin/members |
| 메서드 | GET |
| 권한 | 활성 회사 관리자 |
| 비고 | 자신의 회사 구성원을 UUID 오름차순으로 반환합니다. |
| 스토리 | 비어 있음 |

**Request**

`GET /api/v1/company-admin/members?limit=20`

다음 페이지를 조회할 때는 `?limit=20&cursor=00000000-0000-4000-8000-000000000002`처럼
직전 응답의 `next_cursor`를 전달합니다. `limit`은 1~100이며 기본값은 20입니다.

**Response 200의 data**

```json
{
  "items":[
    {
      "id":"00000000-0000-4000-8000-000000000002",
      "email":"manager@example.com",
      "nickname":"관리자",
      "company_id":"00000000-0000-4000-8000-000000000001",
      "team_id":null,
      "is_company_admin":true,
      "is_active":true
    }
  ],
  "next_cursor":null
}
```

| 상태 | 코드 | 메시지 | 적용 범위 |
| --- | --- | --- | --- |
| 401 | UNAUTHORIZED | 인증이 필요합니다. | 모든 관리자 API, 인증 헤더 누락 시 |
| 403 | INACTIVE_USER | 비활성화된 사용자입니다. | 모든 관리자 API |
| 403 | ADMIN_FORBIDDEN | 관리자 권한이 필요합니다. | 모든 관리자 API |
| 404 | COMPANY_NOT_FOUND | 회사를 찾을 수 없습니다. | 회사 소속 지정, 플랫폼 관리자 팀 소속 변경 |
| 404 | ACCOUNT_NOT_FOUND | 일치하는 회원 정보가 없습니다. | 회사 소속 지정, 팀 소속 변경 |
| 422 | INVALID_REQUEST | 요청 값이 올바르지 않습니다. | 모든 관리자 API |
| 503 | SERVICE_UNAVAILABLE | Database is not configured | 모든 관리자 API |
| 500 | INTERNAL_SERVER_ERROR | 서버 내부 오류가 발생했습니다. | 모든 관리자 API |

### 팀원 배정·이동·해제

| 메서드 | 경로 | 권한 |
| --- | --- | --- |
| PUT | `/api/v1/admin/companies/{company_id}/members/{user_id}/team` | 활성 플랫폼 관리자. 지정한 회사의 구성원만 변경 |
| PUT | `/api/v1/company-admin/members/{user_id}/team` | 활성 회사 관리자. 자신의 회사 구성원만 변경 |

팀을 처음 배정하거나 옮길 때 `team_id`에 UUID를 전달합니다. 새 팀은 새 UUID를 생성해
배정할 구성원에게 공통으로 사용하면 됩니다. 해제할 때는 `{"team_id":null}`을 전달합니다.
팀의 범위는 **회사 UUID와 팀 UUID의 조합**으로 정해집니다. 서로 다른 회사에서 같은 팀
UUID를 사용해도 각 회사의 팀과 공유 기록은 독립적입니다. 회사 미배정 계정은 플랫폼
관리자가 먼저 회사에 배정해야 합니다. 요청한 회사에 대상 계정이 없으면 `ACCOUNT_NOT_FOUND`를
반환합니다.

**Request**

`PUT /api/v1/company-admin/members/00000000-0000-4000-8000-000000000002/team`

```json
{"team_id":"00000000-0000-4000-8000-000000000003"}
```

**Response 200의 data**

```json
{
  "id":"00000000-0000-4000-8000-000000000002",
  "email":"manager@example.com",
  "nickname":"관리자",
  "company_id":"00000000-0000-4000-8000-000000000001",
  "team_id":"00000000-0000-4000-8000-000000000003",
  "is_company_admin":true,
  "is_active":true
}
```

팀 소속 변경은 회사 소속과 관리자 권한에 영향을 주지 않습니다. 값이 바뀌면
`admin_audit_events`의 `team_membership_updated` 이벤트에 수행자, 대상 회사, 대상 계정,
변경 전후 팀 UUID를 저장합니다. 같은 값을 반복하면 현재 소속을 반환합니다.
회사 이동으로 팀 소속이 해제되는 경우에는 기존 `company_membership_updated` 이벤트에
변경 전후 팀 UUID가 함께 기록됩니다.

로컬 검증에는 `postman/collections/team-membership` 컬렉션을 사용할 수 있습니다.
`base_url`, `company_id`, `member_id`, `team_id`, `platform_token`, `company_token`을
테스트 환경에 지정합니다. 컬렉션은 지정된 테스트 계정을 배정한 후 해제합니다.

## 팀원 보기

팀을 옮기거나 해제하면 변경이 성공한 뒤의 목록과 상세 조회부터 이전 팀 공유 기록이
조회 범위에서 빠집니다. 이전 팀원도 이동하거나 해제된 구성원의 기록을 조회할 수
없습니다. 공유 기록은 공유 당시 회사와 팀 범위에 보관됩니다. 같은 회사의 같은 팀으로
복귀하면 기존 공유 기록을 다시 볼 수 있습니다. 기존 회사 미배정 계정에 처음 회사를
배정하면 현재 팀에 공유된 기록도 함께 회사 범위를 부여받습니다.
마이그레이션 시 소유자의 현재 팀과 일치하는 기존 공유 기록에 현재 회사 UUID를 기록합니다.

대화 기록 화면의 공유 버튼을 누르면 그 시점의 제목, 날짜, 종류, 분석 요약, 전사 내용이 팀에 공개됩니다. 공유를 해제하면 이후 팀 조회에서 빠집니다. 원래 고객 목록과 거래 이력은 각 계정에서 관리합니다.

| 메서드 | 경로 | 동작 |
| --- | --- | --- |
| GET | `/api/v1/team/records` | 내 팀의 공유 기록 요약을 페이지 단위로 조회. 미등록 계정은 `team_member: false`와 빈 목록 반환 |
| GET | `/api/v1/team/records/{owner_id}/{record_id}` | 전사를 포함한 공유 기록 상세 조회 |
| PUT | `/api/v1/team/records/{record_id}` | 본인 고객에 연결된 기록을 팀에 등록하거나 같은 기록 ID의 공유 내용을 갱신 |
| DELETE | `/api/v1/team/records/{record_id}` | 내 기록의 공유 해제. 같은 요청을 다시 보내도 성공 |

모든 요청에 `Authorization: Bearer <token>` 헤더가 필요합니다. `record_id`는 영문자, 숫자, 하이픈, 밑줄로 만든 1~100자 문자열입니다.

**PUT 요청 예시**

```json
{
  "customer_id": 123,
  "title": "도입 검토 미팅",
  "date": "2026-12-09",
  "kind": "미팅",
  "fields": {
    "need": "일정 확인",
    "price": "",
    "promise": "자료 전달",
    "timing": "",
    "signal": "",
    "decision": ""
  },
  "lines": [{"time": "00:05", "speaker": "담당자", "text": "자료를 보내주세요."}]
}
```

`kind`는 `미팅` 또는 `통화`이고 `lines`는 생략할 수 있습니다. PUT과 DELETE는 성공하면 `{"success":true,"code":"SUCCESS","message":"요청이 성공적으로 처리되었습니다.","data":null}`을 반환합니다. 인증 실패는 401, 비활성 계정은 403입니다. PUT은 팀 미등록이면 `403 TEAM_MEMBERSHIP_REQUIRED`, 본인 소유 고객을 찾을 수 없으면 `404 CUSTOMER_NOT_FOUND`를 반환합니다. 요청 검증 실패는 `422 INVALID_REQUEST`입니다.

**목록 조회**. `GET /api/v1/team/records?limit=20`의 `limit`은 1~50이고 기본값은 20입니다. 대화 날짜 내림차순이며, 같은 날짜에서는 `owner_id`, `record_id` 오름차순입니다. 다음 페이지는 응답의 `data.next_cursor`를 그대로 `cursor` 쿼리 값으로 전달합니다. 다음 페이지가 없으면 `next_cursor`는 `null`입니다. 각 기록에는 PUT 본문 중 `lines`를 제외한 필드와 `record_id`, `owner_id`, `owner_nickname`, `owned_by_me`, `customer_company`, `customer_name`이 들어갑니다.

**상세 조회**. 목록에서 받은 `owner_id`와 `record_id`를 상세 경로에 사용합니다. 응답의 `data`는 목록의 기록 필드에 `lines`를 추가한 형태입니다. 다른 팀의 기록, 공유 해제된 기록, 존재하지 않는 기록은 모두 `404 TEAM_RECORD_NOT_FOUND`를 반환합니다.

**배포**. 마이그레이션 `e24c4bf5632a`는 기존 전사를 별도 컬럼으로 옮깁니다. 구버전 공유 API의 쓰기를 중지한 상태에서 마이그레이션과 새 백엔드 배포를 진행합니다.

## 실시간 통화 (LiveKit)

사용자 간 음성·영상 통화는 자체 호스팅 [LiveKit](https://docs.livekit.io/home/self-hosting/deployment/) 서버를 거칩니다. backend는 미디어를 다루지 않고, 방 입장용 토큰만 발급합니다. 화상미팅은 로그인한 사용자가 만들고, 회원가입하지 않은 사람도 초대코드로 참여할 수 있습니다.

```text
호스트(로그인) → POST /api/v1/livekit/meetings
       방 이름·초대코드 생성(Redis 저장) → 201 (invite_code, invite_expires_in, url, token, room_name, identity, expires_in)
참가자        → POST /api/v1/livekit/meetings/join  (invite_code, name)
       초대코드 확인 → 그 방의 토큰 발급 → 200 (url, token, room_name, identity, expires_in)
앱/웹 → 응답의 url(wss://...)과 token으로 LiveKit 서버에 직접 접속
```

- **초대코드**: 8자리 영문 대문자·숫자(헷갈리는 `0`·`O`·`1`·`I`·`L` 제외)입니다. 입력할 때 소문자, 앞뒤 공백, 중간의 `-`·공백은 허용합니다. Redis `livekit:invite:{code}`에 방 이름과 호스트 id를 저장하며 `LIVEKIT_INVITE_EXPIRE_SECONDS`(기본 86400초) 뒤 만료됩니다. 없거나 만료된 코드는 `404 MEETING_NOT_FOUND`입니다. 코드는 만료 전까지 여러 번 쓸 수 있습니다.
- **방 이름**: 미팅을 만들 때 서버가 `meeting-<UUID>`로 정합니다. 클라이언트가 정하지 않습니다.
- **참가 API 인증**: `Authorization` 헤더 없이 부를 수 있습니다. 비회원은 `name`(1~30자)이 필수이고 `identity`는 입장할 때마다 새로 만드는 `guest-<16자리 hex>`입니다. 로그인한 회원이 헤더를 보내면 `identity`는 사용자 id이고, `name`을 생략하면 닉네임을 씁니다. 헤더를 보냈는데 토큰이 잘못됐으면 비회원으로 넘기지 않고 `401`입니다.
- **⚠️ 시도 횟수 제한 없음**: 초대코드를 반복해서 넣어 보는 요청을 막는 제한은 아직 없습니다. 코드 경우의 수(약 8.5 × 10^11)와 만료 시간에 기대고 있습니다.
- **기존 토큰 API**: `POST /api/v1/livekit/token`(로그인 필요, `room_name`을 클라이언트가 정함)은 그대로 남아 있습니다. 로그인한 사용자는 방 이름만 알면 어느 방이든 들어갈 수 있으므로, 미팅 방 이름은 응답으로만 알려 줍니다.
- **참가자 정보**: 회원의 `identity`는 사용자 id(UUID), 표시 이름은 닉네임입니다. 같은 사용자가 같은 방에 다시 들어가면 LiveKit이 먼저 있던 연결을 끊습니다.
- **권한**: 발급한 토큰은 그 방 하나에만 입장할 수 있고, 발행·구독·데이터 전송을 모두 허용합니다.
- **만료**: `LIVEKIT_TOKEN_EXPIRE_SECONDS`(기본 600초)는 토큰으로 입장할 수 있는 기한입니다. 초대코드 만료(`LIVEKIT_INVITE_EXPIRE_SECONDS`)와는 별개입니다. 입장한 뒤의 통화 시간은 제한하지 않습니다.
- **설정**: `LIVEKIT_URL`(클라이언트가 접속할 `wss://` 주소), `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`(32바이트 이상)을 모두 채웁니다. 일부만 채우면 서버가 시작되지 않고, 모두 비우면 이 API만 `503 SERVICE_UNAVAILABLE`을 반환합니다. 키와 시크릿은 LiveKit 서버의 `LIVEKIT_KEYS`와 같은 값이어야 합니다.
- **backend 웹소켓**: 두지 않습니다. 시그널링과 미디어는 클라이언트가 LiveKit 서버와 직접 주고받습니다. 상대에게 전화가 왔다고 알리는 기능은 여기에 없습니다.

### 미팅 예약과 목록

화상 미팅 화면의 "예정된 미팅"과 "지난 미팅" 목록은 PostgreSQL `meetings` 테이블이 원본입니다. 예약할 때는 저장만 하고, "시작"을 누를 때 방과 초대코드를 만듭니다.

```text
호스트 → POST /api/v1/livekit/meetings/scheduled  (title, customer_id, scheduled_at) → 201, 저장만
       → GET  /api/v1/livekit/meetings?status=upcoming|past&page=1&size=20
       → POST /api/v1/livekit/meetings/{meeting_id}/start → 방·초대코드 생성, started_at 기록 → 200 (토큰 + 초대코드)
       → POST /api/v1/livekit/meetings/{meeting_id}/end   → ended_at 기록 → 200
```

- **본인 미팅만**: 목록, 시작, 종료는 모두 로그인 사용자 본인의 미팅만 다룹니다. 회사 관리자도 구성원의 미팅을 보지 않습니다. 팀 공유처럼 사용자가 직접 공개하는 기능이 없으므로 팀원에게도 보이지 않습니다. 남의 미팅과 없는 미팅은 같은 `404 SCHEDULED_MEETING_NOT_FOUND`입니다.
- **고객**: `customer_id`는 선택입니다. 보내면 본인 고객이어야 하며, 남의 고객과 없는 고객은 같은 `404 CUSTOMER_NOT_FOUND`입니다. 고객을 삭제해도 미팅은 남고 `customer_id`, `customer_name`, `customer_company`가 `null`이 됩니다.
- **시각**: `scheduled_at`은 시간대가 있는 ISO 8601이어야 합니다(예: `2026-12-10T14:00:00+09:00`). 시간대가 없으면 `422`입니다. 서버는 UTC로 저장하고 응답도 UTC로 돌려줍니다.
- **상태 구분** (요청 시각 기준)
  - `upcoming`: `ended_at`이 비어 있고 `scheduled_at`이 아직 지나지 않은 미팅(같은 시각 포함), `scheduled_at` 오름차순
  - `past`: `ended_at`이 있거나 `scheduled_at`이 지난 미팅, `scheduled_at` 내림차순(최신순)
  - 진행 중인 미팅도 예약 시각이 지나면 `past`에 나옵니다. 예약 시각 전에 미리 시작한 미팅은 끝내기 전까지 `upcoming`에 남습니다.
- **페이지**: 음성 분석 이력 목록(`GET /api/v1/voice/analyses`)과 같은 형식입니다. 쿼리는 `status`(필수), `page`(1~10000, 기본 1), `size`(1~100, 기본 20)이고, 응답은 `items`, `page`, `size`, `total`, `has_next`입니다. 각 항목은 `meeting_id`, `title`, `customer_id`, `customer_name`, `customer_company`, `scheduled_at`, `started_at`, `ended_at`입니다. 방 이름은 목록에 넣지 않습니다.
- **시작**: 응답은 `POST /api/v1/livekit/meetings`와 같은 필드(`url`, `token`, `room_name`, `identity`, `expires_in`, `invite_code`, `invite_expires_in`)에 `meeting_id`, `started_at`을 더한 것입니다. 다시 시작하면 같은 방에 새 초대코드를 발급하고 `started_at`은 처음 값을 유지합니다. 종료한 미팅은 `409 MEETING_ALREADY_ENDED`입니다. LiveKit 설정이 없으면 `503`입니다.
- **종료**: `ended_at`을 기록하고 미팅 항목을 돌려줍니다. 이미 끝난 미팅에 다시 보내도 성공하며 처음 종료 시각을 유지합니다. 시작하지 않은 미팅도 종료할 수 있습니다(지난 미팅으로 옮겨집니다). 이미 발급한 초대코드는 만료될 때까지 그대로입니다.
- **바로 시작한 미팅**: `POST /api/v1/livekit/meetings`는 예전처럼 Redis에만 초대코드를 두고 `meetings` 행을 만들지 않으므로 지난 미팅에 나오지 않습니다.
- **데모 데이터**: 데모 계정에 데모 고객(`flipside-demo.json`의 `customers`)이 있으면 아래 명령으로 같은 파일의 `video_meetings`를 넣습니다. 고객은 이메일, 회사명, 담당자명이 모두 같아야 하며 하나라도 없으면 아무것도 넣지 않습니다. 다시 실행해도 중복으로 들어가지 않습니다.

  ```bash
  python -m app.db.demo_meetings --owner-email <데모 계정 이메일> --fixture ../data/fixtures/flipside-demo.json
  ```

#### Request 예시

`POST /api/v1/livekit/meetings/scheduled` (`Authorization: Bearer <token>`)

```json
{
    "title": "ERP 연동 기술 검토",
    "customer_id": 1,
    "scheduled_at": "2026-12-10T14:00:00+09:00"
}
```

`GET /api/v1/livekit/meetings` (`Authorization: Bearer <token>`, 쿼리 파라미터)

```json
{
    "status": "upcoming",
    "page": 1,
    "size": 20
}
```

`POST /api/v1/livekit/meetings/{meeting_id}/start`, `POST /api/v1/livekit/meetings/{meeting_id}/end` (`Authorization: Bearer <token>`, 경로 파라미터, 본문 없음)

```json
{
    "meeting_id": "32ee41e4-25f7-5f02-bc28-0fe88eba61ad"
}
```

### LiveKit 서버 배포

설정 파일은 [`deploy/livekit/livekit.yaml`](deploy/livekit/livekit.yaml)이며 서버의 `~/flipside/livekit/livekit.yaml`에 둡니다. 키와 시크릿은 설정 파일에 적지 않고 서버의 `~/flipside/.env`에 `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`으로 둡니다. 서버 compose에는 아래 서비스가 있어야 합니다.

```yaml
  livekit:
    image: livekit/livekit-server:v1.13.11
    container_name: flipside-livekit
    command: ["--config", "/etc/livekit.yaml"]
    restart: unless-stopped
    ports:
      - "127.0.0.1:7880:7880"   # 시그널링. 외부 요청은 프록시로만 들어온다.
      - "7881:7881/tcp"         # 미디어(TCP 우회)
      - "7882:7882/udp"         # 미디어(UDP)
    environment:
      LIVEKIT_KEYS: "${LIVEKIT_API_KEY}: ${LIVEKIT_API_SECRET}"
    volumes:
      - ./livekit/livekit.yaml:/etc/livekit.yaml:ro
```

| 포트 | 용도 | 외부 공개 |
| --- | --- | --- |
| 7880/TCP | 시그널링(HTTP/WebSocket) | 열지 않음. nginx가 443에서 TLS를 종료하고 `127.0.0.1:7880`으로 넘김 |
| 7881/TCP | UDP가 막힌 망의 미디어 우회 경로 | 열어야 함 |
| 7882/UDP | 미디어 | 열어야 함 |

- **프록시**: 시그널링은 `wss://`여야 하므로 LiveKit용 서브도메인 `livekit.flipside.o-r.kr`(DNS A 레코드)과 인증서가 필요합니다. 서버 호스트 nginx에 [`deploy/nginx/livekit.conf`](deploy/nginx/livekit.conf)를 API용 설정과 별도로 추가합니다. 이 설정은 `Upgrade`/`Connection` 헤더를 넘기고 `proxy_read_timeout`을 1시간으로 둡니다. 이 값이 짧으면 통화 중 조용한 시그널링 연결을 nginx가 끊습니다.

  ```bash
  sudo certbot certonly --nginx -d livekit.flipside.o-r.kr
  sudo cp livekit.conf /etc/nginx/sites-available/livekit.conf
  sudo ln -s /etc/nginx/sites-available/livekit.conf /etc/nginx/sites-enabled/livekit.conf
  sudo nginx -t && sudo systemctl reload nginx
  ```

- **backend 설정**: backend는 두 곳에서 설정을 읽습니다. 이미지 안의 `.env`(CI가 GitHub `ENV_FILE` 시크릿으로 만듦)와 서버 compose의 `env_file: .env`(서버 `~/flipside/.env`)입니다. 두 곳 모두에 `LIVEKIT_URL=wss://livekit.flipside.o-r.kr`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` 세 값을 함께 둡니다. 일부만 있으면 backend가 시작되지 않고(CI 배포의 헬스 체크도 실패), 모두 없으면 토큰 API가 `503`을 반환합니다. 서버 `.env`를 고친 뒤에는 `docker compose up -d --force-recreate backend`로 반영합니다(`restart`로는 `env_file`을 다시 읽지 않습니다).
- **LiveKit 설정 변경**: CI는 LiveKit과 nginx 설정을 배포하지 않습니다. 설정 파일을 고치면 서버에 직접 복사한 뒤 `docker compose up -d --force-recreate livekit`으로 반영합니다. 진행 중인 통화는 끊깁니다.
- **TURN**: 쓰지 않습니다. 443 외 포트가 모두 막힌 망에서는 접속하지 못합니다.

## 로컬 실행

Python **3.11.x**에서 `backend` 디렉터리로 이동한 뒤:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
uvicorn app.main:app --reload
```

CI와 같은 검사는 `ruff check .`와 `python -m pytest -q tests`로 미리 돌려 볼 수 있습니다.

`.env.example`을 참고해 `.env`를 만듭니다. 인증 API를 쓰려면 PostgreSQL 설정과 32바이트 이상의 무작위 `JWT_SECRET_KEY`가 필요합니다. 예를 들어 `python -c "import secrets; print(secrets.token_urlsafe(32))"`로 생성할 수 있습니다. 테이블은 `alembic upgrade head`로 생성합니다.

이메일을 보내려면 `SMTP_HOST`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`을 모두 채웁니다. 일부만 채우면 서버가 시작되지 않고, 모두 비우면 이메일 기능만 꺼집니다. Gmail은 `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`로 두고 `SMTP_PASSWORD`에 계정 비밀번호가 아닌 앱 비밀번호(16자리, 띄어쓰기 없이)를 넣습니다. 포트 465는 처음부터 TLS로, 그 외 포트는 STARTTLS로 접속합니다.

회원가입 이메일 인증, 비밀번호 재설정, 아이디 찾기는 SMTP와 Redis, PostgreSQL이 모두 연결돼 있어야 동작합니다.

- 인증번호는 6자리 숫자이며 Redis에 해시로만 저장합니다. `EMAIL_CODE_EXPIRE_SECONDS`(기본 600초) 뒤 만료되고, `EMAIL_CODE_MAX_ATTEMPTS`(기본 5회)를 넘게 틀리면 폐기됩니다.
- 같은 주소로는 `EMAIL_CODE_RESEND_COOLDOWN_SECONDS`(기본 60초)에 한 번, 하루 `EMAIL_RECIPIENT_DAILY_LIMIT`(기본 10회)까지 요청할 수 있습니다.
- 서비스 전체로는 하루(UTC 기준) `EMAIL_DAILY_SEND_LIMIT`(기본 250통)까지만 보냅니다. Gmail 한도가 최근 24시간 기준 500명이라, 날짜가 바뀌는 시점에 걸쳐도 넘지 않도록 절반으로 잡았습니다.
- 메일은 응답을 보낸 뒤에 발송하고, 결과를 `email_logs` 테이블에 `pending` → `sent` 또는 `failed`로 남깁니다. `sent`는 SMTP 서버가 접수했다는 뜻이며 수신함 도착을 보장하지 않습니다.
- 비밀번호 재설정 요청은 가입 여부와 관계없이 같은 응답을 줍니다. 비밀번호를 바꿔도 이미 발급된 access token은 만료 시각까지 유효합니다.
- 아이디 찾기는 이름과 전화번호가 모두 일치하는 활성 사용자에게 아이디(이메일) 안내 메일을 보내고, 응답에는 가린 이메일만 줍니다. 가림 규칙은 `@` 앞부분의 앞 2자리만 보여 주고 나머지를 `*`로 채워 항상 10자리로 맞춥니다(`assff11@gmail.com` → `as********@gmail.com`, `a@x.com` → `a*********@x.com`). 일치하는 사용자가 없거나 비활성이면 404입니다.
- 아이디 찾기는 결과와 관계없이 전화번호별로 24시간에 `FIND_ID_PHONE_DAILY_LIMIT`(기본 5회), 클라이언트 IP별로 1시간에 `FIND_ID_IP_HOURLY_LIMIT`(기본 20회)까지 받습니다. 안내 메일은 같은 주소로 쿨다운 안에 다시 보내지 않고, 수신자별·전체 일일 발송 한도를 함께 씁니다. API 앞에 프록시가 있으면 uvicorn의 `FORWARDED_ALLOW_IPS` 환경 변수(`--forwarded-allow-ips`)에 프록시 주소를 넣어야 실제 클라이언트 IP로 셉니다. 그렇지 않으면 모든 요청이 프록시 IP 하나로 묶입니다.
- 이름·전화번호 항목이 생기기 전에 가입한 사용자는 두 값이 빈 문자열이라 아이디 찾기에 걸리지 않습니다.

## 현재 API 상태

| 경로                              | 설명                                  |
| --------------------------------- | ------------------------------------- |
| `GET /health`                     | 서버 프로세스 생존 확인 (DB·Redis 상태는 확인하지 않음) |
| `POST /api/v1/auth/email-verification/request` | 회원가입용 인증번호 메일 발송 (`email`) |
| `POST /api/v1/auth/email-verification/confirm` | 인증번호 확인 (`email`, `code`), 성공 후 30분 안에 가입 |
| `POST /api/v1/auth/signup`        | 회원가입 (`email`, `password`, `nickname`, `name`, `phone`, `company`), 이메일 인증을 마친 주소만 가능. 비밀번호는 영문과 숫자를 포함한 8자 이상, 전화번호는 `010-1234-5678` 또는 `01012345678` 형식 |
| `POST /api/v1/auth/find-id`       | 아이디 찾기 (`name`, `phone`), 일치하는 계정에 아이디 안내 메일 발송 후 가린 이메일 목록 응답 |
| `POST /api/v1/auth/password-reset/request` | 비밀번호 재설정 인증번호 메일 발송 (`email`) |
| `POST /api/v1/auth/password-reset/confirm` | 인증번호 확인 후 비밀번호 변경 (`email`, `code`, `new_password`). 새 비밀번호도 같은 규칙 |
| `POST /api/v1/auth/login`         | 로그인, access token 발급             |
| `GET /api/v1/auth/me`             | 내 정보 조회 (`Authorization: Bearer <token>`) |
| `POST /api/v1/emotion/infer`      | 외부 AI 서비스로 감정 분석 요청       |
| `POST /api/v1/voice/enroll`       | 목소리 등록 (multipart `file`, 인증 필요) |
| `POST /api/v1/voice/analyses`     | 음성 분석 작업 등록, 202 (multipart `file`, `customer_id` 필수, `kind`·`title`·`occurred_at` 선택, 인증 필요) |
| `GET /api/v1/voice/analyses`     | 본인 음성 분석 이력 목록, 최신순 (`page`, `size`, `customer_id` 선택, 인증 필요) |
| `GET /api/v1/voice/analyses/{job_id}` | 음성 분석 상태·결과와 대화 정보 조회 (본인 작업만) |
| `POST /api/v1/images`             | 이미지 업로드, 201 (multipart `file`, 인증 필요) |
| `GET /api/v1/images/{image_id}`   | 이미지 정보와 서명 URL 조회 (본인 것만) |
| `DELETE /api/v1/images/{image_id}` | 이미지 삭제 (본인 것만)              |
| `POST /api/v1/livekit/token`     | 통화 방 입장용 LiveKit 토큰 발급 (`room_name` 필수, 인증 필요) |
| `POST /api/v1/livekit/meetings`  | 화상미팅 생성, 201 (초대코드와 호스트 토큰 발급, 인증 필요) |
| `POST /api/v1/livekit/meetings/join` | 초대코드로 화상미팅 입장 토큰 발급 (`invite_code` 필수, 비회원은 `name` 필수, 인증 선택) |
| `POST /api/v1/livekit/meetings/scheduled` | 화상미팅 예약, 201 (`title`, `scheduled_at` 필수, `customer_id` 선택, 저장만, 인증 필요) |
| `GET /api/v1/livekit/meetings`   | 본인 미팅 목록 (`status=upcoming\|past` 필수, `page`, `size`, 인증 필요) |
| `POST /api/v1/livekit/meetings/{meeting_id}/start` | 예약한 미팅 시작: 방·초대코드 생성, 호스트 토큰 발급, `started_at` 기록 (본인 것만) |
| `POST /api/v1/livekit/meetings/{meeting_id}/end` | 미팅 종료 기록, `ended_at` (본인 것만) |
| `POST /api/v1/customers`          | 고객 등록, 201 (`company_name`, `name` 필수, 인증 필요) |
| `GET /api/v1/customers`           | 내가 등록한 고객 목록, 최근 등록 순   |
| `GET /api/v1/customers/{customer_id}` | 고객 단건 조회 (본인 것만)        |
| `PATCH /api/v1/customers/{customer_id}` | 고객 수정, 보낸 항목만 (본인 것만) |
| `DELETE /api/v1/customers/{customer_id}` | 고객 삭제, 거래 이력 함께 (본인 것만) |
| `POST /api/v1/customers/import`   | 고객 여러 명 가져오기 (최대 1,000명, 건너뛴 줄과 이유 응답) |
| `GET /api/v1/customers/{customer_id}/deals` | 수주·실패 이력 목록 (본인 것만) |
| `POST /api/v1/customers/{customer_id}/deals` | 수주·실패 이력 추가, 201 (본인 것만) |
| `GET /api/v1/calendar?from=&to=` | 기간(한국 날짜, 최대 366일) 안의 대화(`interaction`)와 약속 마감일(`promise_due`). 내 것 + 팀원이 공유한 대화분 (`owned_by_me`로 구분) |
| `GET /api/v1/next-actions`        | 내가 할 일로 남은 약속(담당 `me`, 미완료). 기한이 오늘(한국 날짜)보다 이전이면 `overdue: true`. 본인 것만 |
| `GET /api/v1/customers/relationship-graph?company=` | 고객사 관계도(ai `memory/graph` 결과 그대로). 내 기억 우선, 없으면 팀원이 공유한 대화분만. 볼 수 있는 기억이 없으면 `404 MEMORY_NOT_FOUND` |
| `POST /api/v1/relationship/infer` | 미구현 (501)                          |

인증이 필요한 API는 `app/api/deps.py`의 `get_current_user` 의존성을 사용합니다.

## Docker

```powershell
docker build -t flipside-backend .
docker run --rm -p 8000:8000 flipside-backend
```

운영 환경에서는 연결 설정을 환경 변수나 비밀 관리 서비스로 주입합니다.

워커는 같은 이미지를 command만 바꿔 별도 컨테이너로 실행합니다. 서버의 compose 파일에 `backend-worker`, `memory-worker` 서비스가 있어야 CI 배포가 성공합니다. `memory-worker`는 1개만 띄웁니다. 더 띄워도 DB 잠금을 얻은 하나만 처리합니다.

```yaml
  backend-worker:
    image: yjs0120/spring-boot-app:flipside-backend
    container_name: flipside-backend-worker
    command: ["python", "-m", "app.workers.voice_analysis"]
    restart: unless-stopped

  memory-worker:
    image: yjs0120/spring-boot-app:flipside-backend
    container_name: flipside-memory-worker
    command: ["python", "-m", "app.workers.memory_ingest"]
    restart: unless-stopped
```

이미지에 `.env`가 들어 있으므로 워커도 API와 같은 설정을 씁니다. `depends_on` 등은 서버 compose의 서비스 이름에 맞춰 추가합니다.

## HTTPS 프록시 (nginx)

외부 요청은 서버의 nginx가 80/443에서 받아 TLS를 종료하고 경로에 따라 넘깁니다. 인증서는 certbot이 Let's Encrypt에서 발급해 자동으로 갱신하고, http 요청은 https로 리다이렉트됩니다. 설정은 [deploy/nginx/flipside.conf](deploy/nginx/flipside.conf)와 [deploy/nginx/default.conf](deploy/nginx/default.conf)에 있습니다.

| 경로 (`www.flipside.o-r.kr`) | 넘기는 곳 |
| --- | --- |
| `/api/` | backend 컨테이너 `127.0.0.1:8000` |
| `/health` (이 경로만, `location = /health`) | backend 컨테이너 `127.0.0.1:8000` |
| 그 외 `/` | 프론트 `127.0.0.1:3000` |

- 이 nginx는 서버에 직접 설치돼 있고 다른 서비스도 함께 씁니다. 이 저장소는 `www.flipside.o-r.kr`(`flipside.conf`), `livekit.flipside.o-r.kr`(`livekit.conf`), http 기본 서버(`default.conf`)만 관리합니다.
- `default.conf`는 80 포트의 `default_server`입니다. 등록된 도메인이 아닌 http 요청(IP 직접 접속, www 없는 주소 등)은 응답 없이 끊습니다(`return 444`).
- 443용 기본 서버는 두지 않습니다. 서버 nginx가 1.18.0이라 `ssl_reject_handshake`를 쓸 수 없습니다. 그래서 `https://<IP>`처럼 등록되지 않은 이름으로 들어온 https 요청은 443을 듣는 첫 `server` 블록(`flipside.conf`)이 받습니다.
- nginx 설정은 CI가 배포하지 않습니다. 파일을 고치면 서버의 `/etc/nginx/sites-available/`에 직접 복사한 뒤 `sudo nginx -t && sudo systemctl reload nginx`로 반영합니다.
- 경로를 추가할 때는 `flipside.conf`에 `location` 블록을, 서브도메인을 추가할 때는 `server` 블록(+ 인증서)을 추가합니다. 웹소켓은 공통 `Upgrade`/`Connection` 헤더로 이미 통과하며, 연결을 오래 유지하는 경로만 그 `location`에서 `proxy_read_timeout`을 늘립니다.
- 업로드 크기 상한(`client_max_body_size`)은 `VOICE_RECORDING_MAX_BYTES`에 맞춰 두었습니다. 그 값을 올리면 여기도 함께 올립니다.

처음 설치할 때는 인증서를 먼저 발급합니다. 설정 파일이 인증서 경로를 참조하므로 순서를 바꾸면 nginx가 설정 검사에서 실패합니다.

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot certonly --nginx -d www.flipside.o-r.kr --deploy-hook "systemctl reload nginx"
```

### 서버 설정 교체 순서

서버의 기존 `default`, `flipside.conf`를 `/etc/nginx/backup`에 백업한 뒤 교체합니다. 백업은 `sites-enabled` 안에 두지 않습니다. nginx가 `sites-enabled/*`를 모두 읽으므로 그 안에 두면 같은 설정이 두 번 올라갑니다.

> ⚠️ 교체 전 서버의 `default`는 예전 http 설정입니다. 80 포트 `default_server`로 `/api/`, `/health`는 8000, 나머지는 3000으로 넘깁니다. 교체하면 `http://<서버 IP>`나 `http://flipside.o-r.kr`(www 없음)처럼 등록된 도메인이 아닌 주소로 접속하던 클라이언트는 응답 없이 끊깁니다. 앱·프론트·외부 연동의 접속 주소가 모두 `https://www.flipside.o-r.kr`인지 먼저 확인합니다.

```bash
# 저장소의 deploy/nginx/flipside.conf, default.conf를 서버 홈(~)에 올려 둔 상태에서
sudo mkdir -p /etc/nginx/backup
sudo cp -a /etc/nginx/sites-available/default      /etc/nginx/backup/default.$(date +%Y%m%d%H%M%S)
sudo cp -a /etc/nginx/sites-available/flipside.conf /etc/nginx/backup/flipside.conf.$(date +%Y%m%d%H%M%S)

sudo cp ~/flipside.conf /etc/nginx/sites-available/flipside.conf
sudo cp ~/default.conf  /etc/nginx/sites-available/default
ls -l /etc/nginx/sites-enabled/   # default, flipside.conf, livekit.conf 링크가 있는지 확인
sudo nginx -t && sudo systemctl reload nginx
```

`nginx -t`가 실패하면 reload하지 말고 백업으로 되돌립니다.

```bash
sudo cp /etc/nginx/backup/default.<시각>       /etc/nginx/sites-available/default
sudo cp /etc/nginx/backup/flipside.conf.<시각> /etc/nginx/sites-available/flipside.conf
sudo nginx -t && sudo systemctl reload nginx
```

서버 compose의 `backend`에는 다음 두 항목이 있어야 합니다.

```yaml
  backend:
    ports:
      - "127.0.0.1:8000:8000" # 서버 안에서만 접근. nginx와 CI 헬스 체크가 이 포트를 쓴다.
    environment:
      FORWARDED_ALLOW_IPS: "*" # nginx가 넘긴 X-Forwarded-For/Proto를 uvicorn이 신뢰한다.
```

- `FORWARDED_ALLOW_IPS`를 넣지 않으면 uvicorn이 프록시 헤더를 무시해서, 로그의 클라이언트 IP가 Docker 내부 IP로 남고 FastAPI가 만드는 리다이렉트 주소가 `http://`가 됩니다.
- `"*"`는 8000 포트에 서버 자신만 접근할 수 있을 때 안전합니다. 그래서 `ports`를 `127.0.0.1`에 묶습니다.
- CI의 헬스 체크(`http://127.0.0.1:8000/health`)는 위 `ports` 설정으로 그대로 동작합니다. `ports`를 지우면 배포가 실패로 끝납니다.
