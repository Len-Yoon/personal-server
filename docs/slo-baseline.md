# SLI SLO 에러 버짓 운영 기준 초안

계획된 정지와 장애가 의심되는 관측은 알림에서 구분합니다. 원본 `portal_ready` 값과 SLO 판정은 그대로 유지합니다.

## 문서 정보

| 항목 | 내용 |
|---|---|
| 기준 자료 | 공개 상태 점검 workflow, PrometheusRule, crawler 뉴스 수집 metrics, 운영 참조 |
| 목적 | 최근 7일 운영 점검과 기존 30일 감사 기준을 구분함 |
| 상태 | 초안. 30일 기준선 수집 뒤 목표값을 재검토함 |

## 핵심 요약

일상 점검은 최근 7일, 월간 감사는 30일을 기준으로 합니다. `overall=ok`는 자료 수집 성공을 뜻합니다. 공개 응답, Portal 복제본, 뉴스 수집 상태는 각각 판정합니다.

<a id="뉴스-원시-보존-확장--운영-미적용"></a>
### 뉴스 원시 보존 확장 — 운영 적용 완료

원본에 뉴스 지표가 없는 날은 `not_collected`로 분류합니다. 과거 파일을 소급 수정하거나 누락 시간을 정상으로 계산하지 않습니다.

| 경계 | 확장 내용 | 비고 |
|---|---|---|
| 원본 지표 | initialized·last_success_timestamp_seconds·consecutive_failures 세 gauge, 각 원본 sample timestamp | namespace=personal-server, 60초 평가 격자. 메트릭별 값/시각 6개 분리 질의 |
| 보존 형식 | 기존 capsule의 선택 news 블록, __name__을 제외한 공통 원본 라벨의 SHA256으로 지표 간 source 연결 | 실제 라벨 값·내부 주소를 저장하지 않음. 기존 capsule byte/hash·불변성 유지 |
| 표본 범위 | expected/observed/unknown 및 missing·nonfinite·stale·future_timestamp·ambiguous_sources | 원본 sample 시각의 신선도 한계는 60초임. raw source coverage이며 뉴스 정상률/SLO 판정이 아님. initialized=0·연속 실패 증가도 원문 보존 |
| 수치·회전 | NaN/Inf 문자열은 보존하되 unknown, JSON 비유한 숫자·부적절한 범위/격자/중복은 거부 | 단일 source 교체와 동시에 겹친 source의 모호함을 구분함. 서비스 상태 정책 1800초/실패3회는 그대로임 |
| 자원 상한 | 단일 응답/최종 보관 8MiB, 전체 HTTP 읽기 16MiB, 협력 deadline45초 | 기존 quota384MiB·reserve64MiB·retention35일 유지. 새 프로세스·수집 일정·경보 없음 |
| 구형 자료 | news 미포함은 not_collected, verify에 news_unobserved_dates 추가 | 과거 파일을 재작성하지 않음. 기존 날짜를 새 news로 다시 수집하면 immutable conflict로 거부될 수 있음 |
| health | news_series_unobserved_days 지표 추가 | 새 경보나 자동복구에 연결하지 않음. 과거 자료가 미포함인 날도 포함함 |

뉴스가 포함된 새 파일은 먼저 안전하게 보존한 뒤 coverage가 불완전하면 partial·exit2가 될 수 있고 Kubernetes Job은 Failed로 보일 수 있음. 파일 저장 오류·불완전한 관측·실제 뉴스 수집 실패를 같은 의미로 해석하지 않음.

뉴스 보존 형식을 변경할 때는 수집 이미지의 archive 모듈과 `health.py` ConfigMap을 함께 검증합니다. ConfigMap만 교체하면 수집 코드에 반영되지 않습니다.

현재 관측 원본은 공개 health, K3s Portal Ready, 뉴스 freshness와 Portal HTTP 요청 수·오류·지연시간 지표임. Portal HTTP 계측은 구현·운영 반영되었으며 다른 Compose 서비스에 같은 계측이 있다고 가정하지 않음. 이 문서의 30일 목표값은 여전히 초안임.

Portal의 가용 복제본 최솟값이 0이면 해당 표본의 시각과 실제 백업 구간, 원하는 복제본 수와 가용 복제본 수를 대조합니다. 백업과 겹친 표본도 정상으로 바꾸지 않으며, 표본 수를 정확한 중단 시간으로 환산하지 않습니다.

## 용어와 공통 원칙

| 용어 | 정의 |
|---|---|
| SLI | 서비스 신뢰성을 수치로 관측하는 지표임 |
| SLO | SLI가 기간 내 달성해야 하는 목표값임 |
| 에러 버짓 | `100% - SLO`에 해당하는 허용 실패량임 |
| 관측 불가 | 수집 실패·누락 등으로 SLI를 계산할 수 없는 상태임. 성공으로 간주하지 않음 |

- 주간 운영 점검은 최근 7일을 사용함. 아래 30일 목표는 분기 감사에서 별도로 검토하는 초안이며 주간 판정의 선행 조건으로 사용하지 않음.
- 기준선 수집 기간에는 SLO 위반을 배포 차단이나 자동 변경 조건으로 사용하지 않음.
- 실제 사용자 요청량·응답시간 계측을 추가하기 전까지 health 성공은 사용자 기능 전체 성공을 의미하지 않음.
- 누락된 관측값은 분모에서 제외하지 않음. 데이터 수집 이상으로 별도 기록하고 원인을 확인함.

## 7일 운영 점검

[Portal HTTP 관측성 대시보드](../infra/k8s/README.md#portal-http-grafana-대시보드)는 조회 종료 시각까지 최근 7일을 한 번에 평가함. N100 Prometheus의 기존 보존 한도는 7일·3GB이며 용량 제한이 먼저 걸리면 실제 범위가 짧아짐. 원시 지표를 노트북에 복제하거나 별도 보관하지 않음.

- 1분 구간 10,080개를 분모로 고정함. 각 구간 안의 마지막 표본을 사용하며 이전 구간의 값으로 공백을 채우지 않음. 관측률이 100% 미만이거나 대상이 통째로 사라지면 목표 판정을 보류함. 누락은 장애와 구별함.
- `personal-server`의 Deployment별 가용 복제본이 1개 이상인 분과 0인 분의 비중을 따로 표시함. 두 비중의 합이 관측률임. 백업을 위한 계획 정지와 배포 이력을 대조함. 외부 접속 성공률은 별도 외부 점검에서 확인함.
- 뉴스는 초기화 완료, 마지막 성공 1,800초 이내, 연속 실패 3회 미만을 모두 만족한 분을 집계함. 세 지표 중 하나라도 없는 분은 관측 누락임.
- Portal HTTP 관측률은 `GET /health` 카운터 수집 여부임. 전체 요청 대비 5xx 비율에는 헬스 체크가 포함됨. 요청 증가량이 0이면 비율을 비워 두며, 요청 증가가 있고 5xx 시계열이 전혀 없을 때만 관측된 오류를 0건으로 간주함.
- 기능 사용은 검색어를 넣은 홈 요청을 포함한 `GET /search` 카운터 증가량으로 확인함. 자동 호출·실패도 포함되며 고유 사용자 수와 다름. 짧은 보존 기간과 계측 공백은 요청량 추정에 영향을 줌.

### 주간 허용량 초안

| 대상 | 7일 목표 | 7일 허용량 |
|---|---:|---|
| 공개 Portal 개별 점검 | 99.5% | 5분 간격 2,016건을 모두 측정하면 실패 최대 10건. 시간 기준 환산치는 50분 24초 |
| K3s Portal | 99.5% | 50분 24초. 1분 단위로는 가용 복제본 0인 구간 최대 50개 |
| 뉴스 수집 | 99.0% | 1시간 40분 48초. 1분 단위로는 기준 미달 구간 최대 100개 |

표본 기반 환산치는 실제 중단 시간과 다름. 공개 Portal은 개별 점검 증거가 필요하며 묶음 결과로 대체하지 않음. 아래 30일 표와 쿼리는 분기 감사용 별도 기준으로 보존함. 7일 관측치나 일일 증적 30건을 30일 원시 시계열로 환산하지 않음.

7일 패널은 범위 쿼리로 반복하지 않고 종료 시각에서 한 번만 조회함. 1분 간격은 시계열당 평가 지점 10,080개임. Prometheus 서버의 기본 쿼리당 메모리 내 표본 한도는 5천만 개임. [Prometheus 실행 옵션](https://prometheus.io/docs/prometheus/latest/command-line/prometheus/)에서 확인 가능함. 실제 부하는 시계열 수와 수집 주기에 따라 달라지므로 운영 반영 시 응답 시간·메모리·쿼리 오류를 확인함. 오류는 데이터 없음과 구분하고 한도는 늘리지 않음.

## 1차 SLO 대상

| 대상 | SLI | 데이터 원본 | 제안 SLO | 30일 에러 버짓 | 상태 |
|---|---|---|---:|---:|---|
| 공개 Portal | 완료된 Portal 개별 외부 health 점검의 성공 비율 초안 | GitHub Actions `Public Portal Uptime Monitor` | 99.5% | 약 43회 점검 실패 또는 약 215분 | 서비스별 결과가 없으면 개별 판정 보류 |
| K3s Portal | Prometheus 관측값 중 `portal-web`의 available replica가 1 이상인 비율 | kube-state-metrics | 99.5% | 약 216분 | 30일 원시 지표 미보존·계획 정지 해석 보류 |
| 뉴스 수집 | 초기화된 뉴스 수집이 30분 이내 성공했고 연속 실패도 3회 미만인 관측 비율 | `crawler_news_collection_*` metrics | 99.0% | 약 432분 | 30일 원시 지표 미보존 |
| Compose 웹 서비스 | HTTP 성공률 및 p95 응답시간 | 없음 | 확정하지 않음 | 산정 불가 | 2차 계측 필요 |

공개 Portal의 약 43회는 30일을 5분 간격으로 모두 실행한 8,640회 관측을 전제로 한 환산값임. workflow 실행 누락, GitHub Actions 장애, 점검 결과 보존 정책은 별도로 확인 필요함.

## SLI 계산 기준

### 1. 공개 Portal 가용성

```text
SLI = 성공한 외부 health 점검 횟수 / 완료된 외부 health 점검 횟수 × 100
```

- [공개 점검](../.github/workflows/public-uptime-monitor.yml)의 `Check public service health` 단계는 Portal·뉴스·유튜브·책·거래 5곳의 HTTP 응답과 JSON 서비스명·상태를 확인합니다. 뉴스·유튜브·책은 준비 상태, Portal과 거래는 로그인 화면도 확인합니다.
- `continue-on-error: true`가 적용되므로 전체 실행 상태와 `steps.health.outcome`을 구분합니다. `failed_services`와 서비스별 결과로 실패 대상을 확인합니다.
- 로그인 화면 확인은 실제 인증이나 저장 성공을 보장하지 않습니다. Portal 개별 SLI는 Portal의 점검 근거가 있을 때만 계산합니다.
- 관측 불가: workflow 자체가 실행되지 않았거나 결과를 조회할 수 없는 경우임. 성공률에서 제외하지 않고 별도 누락 건수로 기록함.

### 2. K3s Portal Ready 가용성

```promql
avg_over_time(
  (
    kube_deployment_status_replicas_available{namespace="personal-server",deployment="portal-web"} >= bool 1
  )[30d:]
) * 100
```

- `portal-web`의 desired replica가 0인 계획 정지 상태는 현재 운영 기준에서 정의되지 않았으므로 발생 시 SLO 계산을 보류하고 확인 필요로 기록함.
- Prometheus target down은 Portal 장애와 구분해 별도 관측성 장애로 관리함.

### 3. 뉴스 수집 freshness

```promql
avg_over_time(
  (
    (crawler_news_collection_initialized == bool 1)
    * (time() - crawler_news_collection_last_success_timestamp_seconds <= bool 1800)
    * (crawler_news_collection_consecutive_failures < bool 3)
  )[30d:]
) * 100
```

- 수집 성공 시각이 없는 초기화 구간은 SLO 측정 시작 전 상태로 처리함.
- 위 식은 30일 목표 초안의 수치 조건 예시이며 현재 운영 수집기에 적용한 질의가 아님. 여러 시계열을 하나의 서비스 SLI로 집계하는 방식과 30일 보존은 추가 검증 필요함. `and` 집합 연산 대신 수치 조건을 곱해 거짓인 조건을 0으로 반영함.
- `NewsCollectionStale` 경고와 `freshness-1800-v1`은 30분을 기준으로 합니다. 버전 표시가 없는 15분 기준 기록이 섞인 기간은 동일 기준의 30일 통과로 판정하지 않습니다.
- 이 SLI는 기사 품질이나 분류 정확도가 아니라 수집 freshness만 측정함.

## 에러 버짓 운영 기준

| 버짓 소진 수준 | 운영 조치 | 배포 판단 |
|---:|---|---|
| 0% ~ 50% | 주간 추이 확인 | 정상 진행 가능 |
| 50% 초과 ~ 80% 이하 | 장애 원인과 반복 패턴 검토 | 기능 배포 전 관련 health·rollback 기준 확인 필요 |
| 80% 초과 | 안정성 개선 항목 우선 처리 | 신규 기능 배포는 운영자 검토 필요 |
| 100% 초과 | 인시던트 기록 및 재발 방지 조치 수립 | 자동 배포 차단은 2차 계측·운영 합의 후 결정함 |

현재 단계에서는 에러 버짓을 자동 배포 차단에 연결하지 않음. 기존 안전 배포의 CI·health·rollback 절차를 유지하며, 실제 30일 기준선과 오탐·누락 원인을 확인한 뒤 정책 변경 여부를 결정함.

[독립 릴리스 게이트](slo-release-gate.md)는 이 초안의 7일 Portal Ready 평가 표본을
신뢰성 검증용으로 사용하는 명시 실행 도구임. 소진율 50% 초과 또는 미관측·오래된
증적은 릴리스 실습을 보류하며, 기존 N100 자동배포 workflow·알림·30일 평가 정책에는
연동하지 않음.

## 월간 검토 양식

| 항목 | 기록값 |
|---|---|
| 측정 기간 | 시작일 ~ 종료일 |
| 공개 Portal SLI | % 및 실패·관측 불가 횟수 |
| K3s Portal SLI | % 및 Prometheus target 이상 여부 |
| 뉴스 수집 SLI | % 및 stale·연속 실패 발생 횟수 |
| 에러 버짓 소진 | 대상별 % |
| 주요 원인 | 사실 기반으로 기록함 |
| 조치 결과 | 완료·진행 중·확인 필요 중 하나로 기록함 |
| 다음 기간 변경 | 목표값, 계측, 경고 기준 변경 여부 |

## 2차 계측 범위

Portal HTTP 메트릭·scrape·HTTP 대시보드는 구현되어 있음. 아래 표는 계측 경계를 정리한 것이며, 다른 서비스 확대 및 별도 SLO·버짓 대시보드는 후속 설계 대상으로 구분함.

Portal 홈의 검색 질의가 있는 `GET /` 요청은 Prometheus에서 고정된 `route="/search"` 라벨로 분리함. 검색어 자체는 지표에 포함하지 않으며 일반 홈 요청은 `route="/"`로 유지함.

검색 요청이 없으면 p95를 산정할 수 없습니다. 설계상 병렬 검색 대기 예산은 1.5초이므로, 실제 검색 요청이 7일에 100건 이상 쌓이면 p95 2초를 *잠정 검토선*으로 비교할 수 있음. 2초는 관측으로 검증된 목표가 아니며, 표본·부분 실패율과 함께 재검토한 뒤에만 경보로 활성화함. 검색 요청을 인위적으로 생성해 실제 사용자 기준선에 섞지 않음.

| 항목 | 목적 | 최소 수집 항목 | 제외 사항 |
|---|---|---|---|
| HTTP 요청 메트릭 | 사용자 체감 성공률·지연시간 측정 | 서비스명, method, route 템플릿, 상태 코드, 요청 수, 지연시간 histogram | query string, 사용자 식별자, 요청·응답 본문, 인증 정보 |
| Prometheus scrape 연결 | 서비스별 SLI 계산 | 내부 전용 metrics endpoint와 ServiceMonitor | 공개 metrics 노출 |
| Grafana SLO 대시보드 | 월간 추이·버짓 확인 | SLI, SLO, 버짓 소진, 관측 불가 | 운영 데이터·Secret 표시 |

## 확인 필요 사항

- GitHub Actions의 완료 workflow 결과를 30일 단위로 집계하는 보관·조회 방식 확인 필요함.
- Prometheus의 실제 scrape interval과 보존 기간이 30일 SLO 계산에 충분한지 확인 필요함. 현재 values 파일에는 retention 7일로 기재되어 있어 30일 K3s·뉴스 SLI를 그대로 계산할 수 없음.
- Portal 외 `news`, `memo`, `books`, `trades` 공개 endpoint를 외부 SLO 대상으로 포함할지 운영자 결정 필요함.
- 99.5%와 99.0% 목표는 현재 운영 신호를 바탕으로 한 초안이며, 30일 기준선 수집 뒤 조정 필요함.

## 후속 조치

### 표본 범위와 복원 준비

[검색 SLI 정의](20261027_Portal검색_SLI정의.md)에 HTTP 성공·5xx·p95·의존 검색 완전성의 분자·분모·누락 조건을 구분함. 새 [표본 분석 도구](../infra/k8s/tools/slo-sample-summary.py)는 저장한 replica/원본 timestamp matrix를 읽어 누락·신선도·원시 실패를 분리하며 정확한 중단 시간·에러 버짓은 계산하지 않음.

Prometheus는 보존 기간과 용량 중 먼저 도달한 한도를 적용합니다. 요청한 구간의 유효 표본 비율을 함께 표시하고, 자료가 부족하면 기간 성공률 판정을 보류합니다.

### 일일 증적 읽기 전용 집계

종료일은 수집이 끝난 한국 날짜를 `END_DATE`에 `YYYY-MM-DD` 형식으로 지정합니다.

`infra/k8s/tools/slo-evidence-summary.py`가 기존 `records.json` 배열 또는 해당 ConfigMap JSON을 읽어 기간별 성공·실패·관측 불가·미수집 날짜를 분리함. UTC 수집 시각과 KST 기록 날짜·HTTP 오류 비율 일치·중복 날짜·미래 기록을 검사하며 원본을 변경하지 않음. `overall=ok`는 수집 성공이며 서비스 정상 판정과 구분함.

```sh
python3 infra/k8s/tools/slo-evidence-summary.py --input /tmp/slo-records.json --end-date "${END_DATE:?YYYY-MM-DD}" --days 30
```

특정 날짜를 읽을 때는 `--days` 대신 `--daily-status`를 사용함. 수집 기록은 수집 완료·부분 수집·없음으로, 서비스 점검은 정상·이상 감지·확인 필요로 표시함. 해당 날짜에 기록이 없으면 이전 날짜를 대신 표시하지 않음. 이 표시의 근거는 저장된 증적이며, 예약 Job 자체의 완료 여부는 Kubernetes 실행 기록에서 확인함.

```sh
python3 infra/k8s/tools/slo-evidence-summary.py --input /tmp/slo-records.json --end-date "${END_DATE:?YYYY-MM-DD}" --daily-status
```

일일 HTTP 창의 가중 오류 비율은 요청 수 가중치로 계산하되, 창의 겹침·누락이 있으므로 정확한 기간의 서비스 성공률로 사용하지 않음. 일일 p95는 평균하거나 병합하지 않음. 시간 기반 가용성·에러 버짓은 항상 `not_calculable`로 남김. 예정 수집 시각 전 당일을 종료일로 넣지 않으며, 과거 기록 부족을 정상으로 채우지 않음.

공개 상태 점검에서 403이 발생하면 [모니터의 User-Agent와 응답 차이](reviews/20261005_DevOps실습고도화_검증결과.md)를 확인합니다.

1. 공개 Portal workflow의 최근 30일 성공·실패·누락을 수동 집계해 기준선을 기록함.
2. Prometheus retention을 변경하지 않고, 우선 7일 기준 K3s Portal·뉴스 수집 SLI를 관찰함.
3. 일일 증적 ConfigMap은 최근 30건을 보관하나 원시 30일 시계열을 대체하지 않음. 30일 기준선이 쌓인 뒤 월간 증적의 누락과 목표 산정 방식을 재검토함.
4. Portal HTTP 메트릭의 7일 기준선과 Prometheus target 상태를 확인한 뒤, 다른 서비스 적용 여부를 결정함.

### 감사 읽기 권한과 신선도 판정

- 운영 감사 Role에만 누락된 `slo-daily-evidence`의 `get` 규칙을 UID·규칙 해시·resourceVersion 전제로 추가하는 도구를 준비함. 전체 manifest 설치·일정 변경은 사용하지 않음.
- 증적을 못 읽거나 검증하지 못한 경우 일수는 `unknown`, 원인은 `slo_evidence_reason`의 고정값으로 기록함. 읽을 수 있는 빈 배열의 0일과 구분함. 기존 보고 형식도 relay에서 수용함.
- 신선도 30분은 기존 운영 경보와 목표 초안에 정합화한 새 측정 기준임. 초기화 미완료·연속 실패 3회·30분 초과는 계속 실패함. 24시간 최솟값과 Portal replica 0을 성공으로 완화하지 않음.
- 과거 무버전 15분 행은 보존함. 새 행만 기준 버전을 추가하며 집계·알림은 15분·30분 혼합을 표시함. 과거 기록을 새 기준으로 재평가하거나 30일 시간 기반 SLO를 측정했다고 주장하지 않음.
- 배포 순서는 새 relay → 감사 runner → 제한 RBAC 복구·확인 → 수집기임. 새 기준 행 생성 후에는 이를 읽을 수 없는 과거 runner로 되돌리지 않음. 과거 collector는 병합 시 새 행의 기준 버전을 제거하므로 재실행·이미지 원복을 금지함. 장애 시 승인된 collector 임시 중단으로 쓰기를 멈추고, 버전 보존 호환 writer를 검증한 뒤 재개함. 호환 reader도 유지함.

## 실패 Job 이력과 최신 관측 결측 판정

운영 조회 권한이 있는 환경에서 아래 명령으로 보존된 실패 Job을 대조함. 전체 JSON은 메모리에서만 처리하고 파일이나 로그에 복사하지 않음. Kubernetes 리소스 수정·삭제나 경보 무음 처리는 수행하지 않음.

```bash
set -o pipefail
sudo -n k3s kubectl get jobs,pods -A -o json | python3 infra/k8s/tools/slo-job-status.py
```

- `Failed=True`만 실패 이력으로 분류함. 동일 namespace·CronJob 이름·controller UID에 속하고, 실패 전환 시각보다 늦게 생성된 `Complete=True` Job이 있으면 `historical`로 표시함. 후속 실행의 성공은 과거 실패 일자의 보충을 뜻하지 않음.
- 후속 실행 중, 시간 정보 부족, 수동 Job, CronJob 재생성 등은 `unresolved`로 남김. 서비스 장애 여부는 외부 health와 개별 로그로 확인함. 목록에 없는 실행이나 일정 누락은 이 도구로 판정할 수 없음. 도구 종료 코드는 미해결 건이 있으면 2, 입력 오류는 1, 그 외에는 0임.
- `monitoring/slo-observation-archive`의 실패 Job에 UID로 연결된 유일한 실패 Pod에서 `archive` 컨테이너 종료 코드 2가 확인되면 `partial`로 구분함. 코드 1이나 Pod 증거 부족은 `failed`로 유지함. 원본 로그의 UTC 날짜·요약·해시와 파일 검증 결과를 대조함. 전원 중단 등 원인은 별도 기록으로 확인하며 결측을 0이나 정상으로 채우지 않음.

### 정기 실행 누락과 보존된 실패 이력

[실행 누락 경보](../infra/k8s/monitoring/check-continuity.yaml)는 KST 기준으로 각 기한이 지난 뒤에도 5분간 증거가 없으면 Telegram으로 알립니다. 예약 작업 삭제, 일시 중지, kube-state-metrics 수집 장애도 점검합니다. 기존 릴레이는 미등록 경보를 `운영 상태 경고`로 표시합니다. Prometheus에서 `ALERTS{alertstate="firing",namespace="monitoring",cronjob!=""}`의 `cronjob`과 경보 설명을 확인합니다.

| 작업 | 예약 | 확인 기한 | 필요한 증거 |
|---|---|---|---|
| `slo-daily-evidence` | 02:15 | 02:28 | 당일 예약 실행 |
| `backup-notification-check` | 04:20 | 05:25 | 당일 예약 실행 및 점검 프로세스 성공 |
| `slo-observation-archive` | 09:10 | 09:43 | 당일 예약 실행 |

점검 성공은 백업 자체의 성공과 구분합니다. 관측 결측을 발견한 작업도 실행 이력은 남습니다. 실제 결과는 개별 경보와 원본으로 확인합니다. 일정 변경 시 `startingDeadlineSeconds`와 `activeDeadlineSeconds`를 합한 유예 시간, 첫 유효 기한과 테스트를 함께 조정합니다.

Helm 설치·갱신 시 [후처리기](../infra/k8s/tools/monitoring-dashboard-post-renderer.py)는 기존 `KubeJobFailed`의 [조건식](../infra/k8s/monitoring/job-failure.promql)만 교체하고 15분 대기와 경고 등급을 유지합니다. 위 세 작업과 `personal-server/trade-results-uploader`에 한해 동시 실행 금지(`Forbid`), 같은 namespace·CronJob 소유자 이름, 현재 CronJob 생성 이후의 실패 Job, 그보다 늦게 생성된 성공 Job이 모두 확인되면 이전 실패 경보를 해제합니다. Prometheus에서 소유자 UID와 실패 전환 시각은 확인할 수 없어 재생성·수동 실행이 의심되면 위 `slo-job-status.py`로 대조합니다. 과거 실패 기록과 원본은 남깁니다.

### 재기동과 결측 시각 대조

N100의 WSL에서 `day`에 보존 파일의 UTC 날짜를 지정해 실행합니다.

```bash
set -o pipefail
day=$(date -u -d yesterday +%F)
sudo -n k3s kubectl -n monitoring exec deploy/slo-observation-health -- cat "/archive/observations/$day.json.gz" |
  python3 -IB infra/k8s/tools/slo-observation-reboot.py
```

원본 해시와 구조를 확인한 뒤 복제본·뉴스 결측을 최근 WSL 커널 부팅 전후 5분(`near_boot`)과 그 밖의 시점(`other`)으로 나눕니다. 겹친 구간의 첫 시각과 마지막 시각은 KST로 표시합니다. 이전 부팅이나 Windows 재시작 여부는 별도 이벤트 로그로 확인합니다. 시간 일치만으로 원인을 확정하거나 결측을 정상으로 바꾸지 않습니다.

일별 알림은 위의 WSL 근접 진단과 별도로 [Windows 재부팅 기록](../infra/k8s/tools/windows-observation-reboots.ps1)을 확인합니다. Windows가 계획된 재시작으로 표시한 요청(User32 1074), 정상 종료(EventLog 6006), 부팅(Kernel-General 12)이 120초 안에 순서대로 있고 비정상 종료(41·6008)가 없어야 합니다. Windows 업데이트가 요청한 계획 재시작도 포함됩니다. WSL만 다시 시작하거나 Windows 기록이 불명확하면 이 예외를 적용하지 않습니다.

- 15초 간격 복제본 결측 1~20개가 한 구간에 연속되고, 뉴스 결측이 있다면 1분 간격 최대 5개가 같은 구간에 연속되어야 합니다. 두 구간의 전체 첫 표본부터 마지막 표본까지는 300초 미만이어야 합니다.
- 첫 결측은 요청 15초 전부터 허용하고 복제본 결측은 부팅 후 75초 안에 시작해야 합니다. 마지막 결측은 부팅 후 5분 이내여야 합니다. 뉴스는 복제본 구간 앞뒤 60초 안에 있어야 합니다.
- UTC 날짜 경계에 걸린 공백, 관측된 복제본 실패, 검색 미보존, 비정상 수치·미래 시각, 별도 결측이 있으면 경보를 유지합니다. 예외 판정은 누락·오래된 값·출처 중복만 허용합니다.
- 조건을 모두 만족하면 `latest_planned_reboot_gap=1`을 내보냅니다. 수집은 종료 코드 0으로 끝나고 04:20 점검은 `planned_reboot`를 기록합니다. 관측 원본, 결측 수, `latest_partial=1`과 가동률 산정은 그대로 유지합니다. 실시간 장애와 백업 실패 알림에는 이 예외를 적용하지 않습니다.

읽기 전용 검증기는 점검을 마친 뒤 5분 후 다시 실행합니다. 매번 디렉터리와 파일 안전 조건을 검사하고 모든 압축 파일을 읽어 SHA-256을 계산합니다. 직전 검증과 파일명·압축 해시가 같으면 메모리에 보관한 일별 요약을 재사용합니다(최대 64개). 최신 파일이 바뀌거나 재부팅 증빙이 변경·삭제되면 최신 파일을 다시 분석합니다. UTC 날짜, 누락 일수와 여유 공간은 매번 확인합니다.

검증에 60초를 넘기면 자식 프로세스를 종료하고 검증 실패와 시간 초과를 표시합니다. 시간 초과·검증 오류·재시작 후 첫 점검과 단발성 `--snapshot`은 전체 파일을 다시 분석합니다. 게시 작업과 겹치면 검증 성공 시각을 갱신하지 않고 다음 주기에 재검사합니다. PVC에 캐시를 쓰지 않습니다.

읽기 전용 검증기는 검증한 최신 보존 파일에 대해 `slo_observation_archive_latest_partial`을 제공함. 같은 접두사의 `latest_replica_unknown_samples`, `latest_search_unobserved`, `latest_news_unobserved`로 누락 범위를 구분함. 검색은 기존 시계열 보존 기준을 사용함. 구형 파일의 미수집 블록도 미관측으로 표시하며 파일이 없으면 최신 지표를 내보내지 않음.

매일 09:10 KST에 전날 UTC 기준 1,440개의 뉴스 관측 시점을 검증합니다. `ObservationArchiveCoveragePartial`은 검증 성공 상태에서 최신 파일의 경고 조건이 10분 지속되면 발생합니다.

- 복제본과 검색이 온전하고 뉴스의 단순 누락(`missing`)만 1~4개이면 `latest_minor_news_gap=1`로 표시합니다. 수집 작업은 종료 코드 0으로 끝나며 파일·로그의 `partial`과 `latest_partial=1`은 유지합니다. 백업 시간대 여부로 원인을 단정하지 않습니다.
- 위 계획 재부팅 조건에 해당하지 않는 하루 누적 5개 이상, 오래된 값, 출처 중복, 비정상 값이나 다른 항목의 결측은 기존 경고 대상입니다. 새 지표가 없는 구버전도 기존 판정을 따릅니다. 수집 작업의 경고 대상 결측은 종료 코드 2, 저장·입력 오류는 1입니다. 기존 실패 Job은 지우지 않습니다.
- 실시간 뉴스 필수 지표가 5분 연속 사라지면 별도로 `PortalObservationGap`이 발동합니다. 뉴스 수집 지연·실패, 무결성·날짜 누락·용량과 `KubeJobFailed` 경보는 유지합니다.
- 해제 시 검증 성공, 최신 보존 날짜, 미확인 누락 일수와 실제 결측 수를 함께 확인합니다. 후속 파일이 정상 또는 소량 누락이면 경보가 해제되며 과거 결측은 복원되지 않습니다.

운영 반영 시 기존 수집 이미지 digest와 의무 시작일·누락 확인 구간으로 `slo-observation-health.py --render`를 실행합니다. `--job-patches`는 별도로 실행하여 두 작업의 불변 코드 ConfigMap과 이름별 전략적 병합 패치를 생성합니다. 설치용 CronJob 전체를 다시 적용하면 안 됩니다.

1. 이전 검증기·규칙·두 작업의 설정과 기존 코드 ConfigMap을 보존합니다. Windows 기록을 확인하고 승인된 범위에서 게시합니다.
2. 불변 ConfigMap을 생성하고 읽기 전용 검증기의 코드와 재부팅 기록 마운트를 갱신합니다. 기록은 선택적 디렉터리 마운트로 읽습니다. 파일을 읽지 못하면 예외가 꺼집니다.
3. 새 지표 수집과 원본 검증 성공을 확인하고 PrometheusRule과 `slo-observation-archive`, `backup-notification-check`의 코드 마운트를 적용합니다. 보존 PVC·이미지·일정은 유지합니다.
4. 복구 시 이전 규칙과 두 작업의 템플릿, 검증기 템플릿과 부팅 후 게시 호출을 복원합니다. 기존 원본이나 실패 이력은 삭제하지 않습니다.
