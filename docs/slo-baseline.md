# SLI SLO 에러 버짓 운영 기준 초안

맥 종료와 무관한 N100 일회성 검증은 사용자 승인 후 설치되어 2026-10-21 02:20에 완료함. 신규 기준·기존 29행 보존·자기 예약/임시 파일 정리와 사용자의 Telegram 실제 수신이 확인됨. 기존 정기 수집 예약은 유지함. [적용 계획](reviews/20261020_N100정기수집검증_적용계획.md)과 [완료 결과](reviews/20261021_N100검증완료_Portal판정_확인결과.md)를 참조함.

계획된 백업 정지와 실제 장애로 의심되는 관측을 Telegram에서 구분하는 보완은 [알림 구분 적용 계획](reviews/20261021_계획백업정지_알림구분_적용계획.md)을 따름. 원시 `portal_ready`·수집 기준·정상 일수·계획 정지의 SLO 포함 정책은 보존하며 알림 설명만 분리함. 저장소 구현·검증과 운영 적용은 별도이며, 종료된 일회성 예약을 재생성하거나 과거 결과를 변경하지 않음.

## 문서 정보

| 항목 | 내용 |
|---|---|
| 문서명 | SLI SLO 에러 버짓 운영 기준 초안 |
| 작성일 | 2026-09-14 |
| 운영 상태 대조 | 2026-11-02 읽기 점검, 이전 날짜별 근거는 본문에 보존 |
| 기준 자료 | 공개 상태 점검 workflow, PrometheusRule, crawler 뉴스 수집 metrics, 운영 참조 |
| 목적 | 최근 7일 운영 점검과 기존 30일 감사 기준을 구분함 |
| 상태 | 초안. 30일 기준선 수집 뒤 목표값을 재검토함 |

## 핵심 요약

2026-11-02 21:30~21:44 KST 후속 읽기에서 최근 일일 기록 30/30일·미수집/미관측 0일을 확인함. freshness 기준은 이전 17행·현재 13행이 혼재하며, 원시 보존은 10/26~11/1 UTC의 필요 7일 전부 존재함. 최신 일일 판정은 공개 health·Portal Ready·Crawler 모두 ok이고 현재 Portal desired/Ready/available은 각 1임. 검색 원본은 10/26 하루 empty_or_missing이고 이후 6일은 preserved임. 수집·보존은 정상 범위이나 동일 기준 30일 또는 시간 기반 SLO·에러 버짓 완료로 판정하지 않음. [후속 실측·계속 관측할 조건](reviews/20261027_V1_SLO기록_읽기점검.md#7-2026-11-02-중복-제외-후-실제-slo-누적-점검)을 기준으로 기존 수집을 유지함.

<a id="뉴스-원시-보존-확장--운영-미적용"></a>
### 뉴스 원시 보존 확장 — 운영 적용 완료

기존 운영 archive가 Portal replica·검색만 보존해 기간을 기다리는 것으로 뉴스의 시간 기반 30일 SLO를 계산할 수 없는 범위를 보완함. 기존 archive/health 도구에 아래 선택 블록을 추가하고, 2026-11-03 사용자 승인 후 [PR #478](https://github.com/Len-Yoon/personal-server/pull/478)의 main `25b631bc6eac8f3ff1a8bca2b1430d82e94689d6`을 N100에 동기화하여 관측 도구 한정 운영 적용을 완료함. 기존 10/26~11/2 UTC의 8일 자료는 그대로이며 뉴스 원본을 소급 추가하지 않음. 첫 신규 뉴스 원본 저장은 다음 정기 실행인 **2026-11-04 09:10 KST 이후 확인 필요**함.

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

**news 대응 archive 모듈이 든 새 이미지와 health.py를 담은 source-bound ConfigMap 조합**으로 적용함. 이미지의 archive 모듈을 사용하는 기존 구조이므로 health ConfigMap만 바꾸는 적용은 지원하지 않음. 불변 이미지 manifest `sha256:8a3cbd9498294c0bea4510c6b551d43bb5b6745ab2e119c1c2ffa8872668c748`과 코드 ConfigMap `slo-observation-health-code-9cacf2a0bc868ec1`을 검증하고, health Deployment의 이미지·코드 참조·코드 SHA와 collector CronJob의 이미지만 제한 변경함. 전체 manifest·PVC·Secret·앱·Helm·일정은 재적용하지 않음.

사후 실제 실행 코드 3종의 SHA·worker 성공·감시 지표 15개, 기존 8일 파일의 byte/hash, 미추적 2파일의 내용·권한 및 기존 감시 자원·PVC·일일 증적·앱 설정 보존을 자기 검증과 별도 운영 검토로 확인함. 앱 4개는 desired와 Ready가 같고 Portal·관측 도구는 독립 사후 10초 간격 3회씩 HTTP 200임. 작업 소유 전송 파일은 정리하고 복귀용 기존 이미지·코드는 보존함. 자동 Deploy N100은 blocked_path로 제외됐으며 이번 실제 제한 수동 적용과 구분함.

새 Pod의 메모리 전용 실제 질의에서 11/2 UTC 뉴스 표본 1,440/1,440·unknown 0을 확인했으나 archive 파일은 쓰지 않음. `news_series_unobserved_days=8`은 기존 8일 자료에 뉴스 원본이 없음을 나타내는 예상값이며, 뉴스 서비스 실패 또는 30일 SLO 달성 여부가 아님. 첫 자연 저장·이후 누적 coverage·시간 기반 SLO 평가는 별도 확인 대상으로 유지함.

현재 관측 원본은 공개 health, K3s Portal Ready, 뉴스 freshness와 Portal HTTP 요청 수·오류·지연시간 지표임. Portal HTTP 계측은 구현·운영 반영되었으며 다른 Compose 서비스에 같은 계측이 있다고 가정하지 않음. 이 문서의 30일 목표값은 여전히 초안임. 일일 SLO 수집기는 freshness 다중 시계열 집계 보완을 운영 적용하고 자동 실행을 활성화했으며, 2026-09-23 예약 실행이 성공함. [원인 분석](reviews/20260921_SLO증적실패_원인분석.md)과 [운영 적용 검증 결과](reviews/20260922_뉴스_SLO_운영적용_검증결과.md)를 구분해 참조함.

2026-09-27 읽기 전용 점검에서 일일 증적은 9월 16~27일의 12건만 확인됐고, 공개 감시 workflow는 9월 24~26일 각각 6·6·7회 실행됨. 5분 간격의 30일 전체 관측을 전제로 한 성공률·에러 버짓은 현재 산정할 수 없음. 최신 일일 기록의 `public_health`, `portal_ready`, `crawler_freshness`는 모두 `failed`였으나 현재 공개 Portal health의 별도 1회 조회는 HTTP 200이었음. 일일 기록이 과거 24시간 구간을 평가한다는 점과 현재 상태를 구분함. 당시 공개 health 응답 코드는 증적에 저장되지 않아 확인 필요함.

2026-09-28 읽기 전용 재점검에서 세 세부 항목은 계속 `failed`이고, Job의 `overall=ok`는 자료 수집 성공만 뜻함. Portal의 24시간 가용 replica 최솟값 0은 정기 백업 완료 시각과 겹치므로 계획 정지 영향으로 추정하되 원시 값을 성공으로 바꾸지 않음. 뉴스 freshness의 24시간 최솟값 0은 15분 초과 수집 공백을 의미함. 공개 health의 02:15 KST 비-200 코드는 과거 로그에 없어서 확인 필요이며, [운영 반영 사전검토](reviews/20260928_Book_SLO_뉴스백업_운영반영_사전검토.md)의 진단 이미지는 이후 비-200 코드만 기록하도록 준비됨. 세 항목의 실패가 곧 30일 SLO 목표 위반을 뜻하지는 않으며, 목표 비율은 원시 관측과 계획 정지 해석을 확정한 뒤 별도 산정함.

2026-10-21 02:15 정기 기록은 `freshness-1800-v1`, 공개 health와 Crawler는 `ok`, Portal은 `failed`임. 수집 시각에 고정한 Prometheus 조회에서 과거 24시간의 가용 replica 최솟값은 0임. 해당 구간의 0 표본은 10/20 02:30:52·02:31:07이며, 성공한 Portal 백업(02:30:25~02:31:16) 안에 포함되고 당시 desired/available replica 모두 0이었음. 백업의 쓰기 중지 절차와 일치함. 수집 이후인 10/21 02:30 백업은 이 행의 원인에 포함하지 않음. 10/21 09:09 현재 조회는 desired/ready/available replica 1, Pod Running·재시작 0임. 계획 정지를 `ok`로 치환하거나 2개 표본을 정확한 중단 시간으로 해석하지 않으며, [상세 결과](reviews/20261021_N100검증완료_Portal판정_확인결과.md)에 원본 시각과 관측 범위를 기록함.

2026-10-27 읽기 점검에서 최근 30일 일일 기록 30건·누락 0건을 확인함. 신규 `freshness-1800-v1` 7행과 과거 기준 23행이 혼재함. 최신 Portal failed의 평가 구간에는 백업 예정 시각의 desired/available 0과 승인 배포 시각의 available 0이 함께 관측됨. 현재 Ready/available 각 1이며 일일 실패 비율을 시간 기반 가동률·에러 버짓으로 사용하지 않음. [최신 읽기 결과](reviews/20261027_V1_SLO기록_읽기점검.md)에 관측 범위와 미확인을 기록함.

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
| 공개 Portal | 완료된 Portal 개별 외부 health 점검의 성공 비율 초안 | GitHub Actions `Public Portal Uptime Monitor` | 99.5% | 약 43회 점검 실패 또는 약 215분 | 현재 4종 묶음 단계·관측 누락으로 Portal 개별 SLO 산정 보류 |
| K3s Portal | Prometheus 관측값 중 `portal-web`의 available replica가 1 이상인 비율 | kube-state-metrics | 99.5% | 약 216분 | 30일 원시 지표 미보존·계획 정지 해석 보류 |
| 뉴스 수집 | 초기화된 뉴스 수집이 30분 이내 성공했고 연속 실패도 3회 미만인 관측 비율 | `crawler_news_collection_*` metrics | 99.0% | 약 432분 | 30일 원시 지표 미보존 |
| Compose 웹 서비스 | HTTP 성공률 및 p95 응답시간 | 없음 | 확정하지 않음 | 산정 불가 | 2차 계측 필요 |

공개 Portal의 약 43회는 30일을 5분 간격으로 모두 실행한 8,640회 관측을 전제로 한 환산값임. workflow 실행 누락, GitHub Actions 장애, 점검 결과 보존 정책은 별도로 확인 필요함.

## SLI 계산 기준

### 1. 공개 Portal 가용성

```text
SLI = 성공한 외부 health 점검 횟수 / 완료된 외부 health 점검 횟수 × 100
```

- 현재 workflow의 단계 이름은 `Check public service health`이며 Portal·News·YouTube·Book 4종을 한 단계에서 조회함. 단계 성공은 네 curl 요청이 모두 성공했다는 근거이나, 단계 실패만으로 Portal 개별 실패를 확정할 수 없음.
- 단계는 `continue-on-error: true`이므로 workflow 전체 success를 health 단계 성공으로 대용하지 않음. 단계의 표시 conclusion과 원시 outcome도 구분함. 기존 후속 script에 렌더링된 `steps.health.outcome` 로그 등 직접 증거로 4종 묶음 결과를 대조하며 원시 근거가 없으면 확인 필요로 남김.
- curl은 HTTP 오류/접속 실패를 검사하지만 JSON status·본문·업무 기능 성공을 검증하지 않음. Portal 개별 SLI는 별도 서비스별 증거가 있는 범위에서만 산정함. 목표 초안·운영 workflow는 이번 문서 보완으로 변경하지 않음.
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
- `NewsCollectionStale` 경고는 30분 조건을 사용하며, 보완 전 운영 일일 증적 collector의 freshness 기준은 15분·연속 실패 3회 미만이었음. 2026-10-19 보완 코드는 정상 수집 간격 900초와 같은 경계값으로 생기는 반복 실패를 막기 위해 30분으로 정합화함. 2026-10-20 사용자 승인으로 이미지·읽기 권한 운영 적용과 실제 감사·알림 수신을 확인했으며, 새 기준 기록의 실제 정기 저장은 2026-10-21 02:15 KST 완료 기록과 2026-10-27 읽기 점검의 7개 행에서 확인함. [운영 적용 결과](reviews/20261020_SLO보완_운영적용결과.md)를 따름. 새 기록의 `criteria_version=freshness-1800-v1`과 무버전 과거 15분 기록을 구분함. 혼합 기간은 동일 기준 30일 통과로 판정하지 않으며 원본을 재작성하지 않음.
- 이 SLI는 기사 품질이나 분류 정확도가 아니라 수집 freshness만 측정함.

## 에러 버짓 운영 기준

| 버짓 소진 수준 | 운영 조치 | 배포 판단 |
|---:|---|---|
| 0% ~ 50% | 주간 추이 확인 | 정상 진행 가능 |
| 50% 초과 ~ 80% 이하 | 장애 원인과 반복 패턴 검토 | 기능 배포 전 관련 health·rollback 기준 확인 필요 |
| 80% 초과 | 안정성 개선 항목 우선 처리 | 신규 기능 배포는 운영자 검토 필요 |
| 100% 초과 | 인시던트 기록 및 재발 방지 조치 수립 | 자동 배포 차단은 2차 계측·운영 합의 후 결정함 |

현재 단계에서는 에러 버짓을 자동 배포 차단에 연결하지 않음. 기존 안전 배포의 CI·health·rollback 절차를 유지하며, 실제 30일 기준선과 오탐·누락 원인을 확인한 뒤 정책 변경 여부를 결정함.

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

Portal 홈의 검색 질의가 있는 `GET /` 요청은 Prometheus에서 고정된 `route="/search"` 라벨로 분리함. 검색어 자체는 지표에 포함하지 않으며 일반 홈 요청은 `route="/"`로 유지함. Grafana에 검색 p95 패널을 추가하지만, 코드 병합만으로 운영 계측이 시작된 것은 아님. 2026-09-27 외부 시험 질의 8회의 응답은 모두 HTTP 200, 왕복 시간은 0.207~0.417초였음. 이 작은 표본은 운영 검색 p95나 30일 SLO가 아님. 기존 Portal 전체 p95 알림은 유지하고 검색 전용 경보 임계값은 운영 기준선 확인 뒤 결정함.

2026-09-28 16:33 KST N100 Prometheus를 읽기 전용으로 조회함. 최근 24시간과 7일의 `GET /search` 요청 증가량은 각각 0건이고, 7일 histogram p95는 `NaN`으로 산정 불가함. 지난 7일의 검색 counter 최댓값 1과 1,246개 scrape 표본은 이전 검색 계측 기록이 남아 있음을 보여주지만, 현재 트래픽에서 지연 분포를 추정할 근거는 아님. 따라서 검색 전용 운영 SLO·경보 임계값은 **확인 필요**로 유지함. 설계상 병렬 검색 대기 예산은 1.5초이므로, 실제 검색 요청이 7일에 100건 이상 쌓이면 p95 2초를 *잠정 검토선*으로 비교할 수 있음. 2초는 관측으로 검증된 목표가 아니며, 표본·부분 실패율과 함께 재검토한 뒤에만 경보로 활성화함. 검색 요청을 인위적으로 생성해 실제 사용자 기준선에 섞지 않음.

| 항목 | 목적 | 최소 수집 항목 | 제외 사항 |
|---|---|---|---|
| HTTP 요청 메트릭 | 사용자 체감 성공률·지연시간 측정 | 서비스명, method, route 템플릿, 상태 코드, 요청 수, 지연시간 histogram | query string, 사용자 식별자, 요청·응답 본문, 인증 정보 |
| Prometheus scrape 연결 | 서비스별 SLI 계산 | 내부 전용 metrics endpoint와 ServiceMonitor | 공개 metrics 노출 |
| Grafana SLO 대시보드 | 월간 추이·버짓 확인 | SLI, SLO, 버짓 소진, 관측 불가 | 운영 데이터·Secret 표시 |

## 확인 필요 사항

- GitHub Actions의 완료 workflow 결과를 30일 단위로 집계하는 보관·조회 방식 확인 필요함.
- Prometheus의 실제 scrape interval과 보존 기간이 30일 SLO 계산에 충분한지 확인 필요함. 현재 values 파일에는 retention 7일로 기재되어 있어 30일 K3s·뉴스 SLI를 그대로 계산할 수 없음.
- Portal 외 `news`, `memo`, `books` 공개 endpoint를 외부 SLO 대상으로 포함할지 운영자 결정 필요함.
- 99.5%와 99.0% 목표는 현재 운영 신호를 바탕으로 한 초안이며, 30일 기준선 수집 뒤 조정 필요함.

## 후속 조치

### 2026-10-27 표본 범위·복원 준비 보완

[검색 SLI 정의](20261027_Portal검색_SLI정의.md)에 HTTP 성공·5xx·p95·의존 검색 완전성의 분자·분모·누락 조건을 구분함. 새 [표본 분석 도구](../infra/k8s/tools/slo-sample-summary.py)는 저장한 replica/원본 timestamp matrix를 읽어 누락·신선도·원시 실패를 분리하며 정확한 중단 시간·에러 버짓은 계산하지 않음.

실제 7일 요청 구간은 60초 간격 평가 10,081개 중 7,946개만 유효하며 missing 2,135개임. 실효 보존은 `1w or 3GiB`, 가장 오래된 저장 시각은 10/21 21:00 KST로 확인함. 설정이 7일이어도 요청한 7일 전체 관측이 확보된 것은 아니므로 coverage 78.8215%를 함께 표시하고 기간 성공률은 보류함. [통합 검증 기록](reviews/20261027_V1_신뢰성고도화_검증결과.md)에 실제 자료·실패 보완·운영 미변경·미완료 경계를 기록함.

### 2026-10-05 읽기 전용 집계 보강

`infra/k8s/tools/slo-evidence-summary.py`가 기존 `records.json` 배열 또는 해당 ConfigMap JSON을 읽어 기간별 성공·실패·관측 불가·미수집 날짜를 분리함. UTC 수집 시각과 KST 기록 날짜·HTTP 오류 비율 일치·중복 날짜·미래 기록을 검사하며 원본을 변경하지 않음. `overall=ok`는 수집 성공이며 서비스 정상 판정과 구분함.

```sh
python3 infra/k8s/tools/slo-evidence-summary.py --input /tmp/slo-records.json --end-date 2026-10-04 --days 30
```

특정 날짜를 읽을 때는 `--days` 대신 `--daily-status`를 사용함. 수집 기록은 수집 완료·부분 수집·없음으로, 서비스 점검은 정상·이상 감지·확인 필요로 표시함. 해당 날짜에 기록이 없으면 이전 날짜를 대신 표시하지 않음. 이 표시의 근거는 저장된 증적이며, 예약 Job 자체의 완료 여부는 Kubernetes 실행 기록에서 확인함.

```sh
python3 infra/k8s/tools/slo-evidence-summary.py --input /tmp/slo-records.json --end-date 2026-11-27 --daily-status
```

일일 HTTP 창의 가중 오류 비율은 요청 수 가중치로 계산하되, 창의 겹침·누락이 있으므로 정확한 기간의 서비스 성공률로 사용하지 않음. 일일 p95는 평균하거나 병합하지 않음. 시간 기반 가용성·에러 버짓은 항상 `not_calculable`로 남김. 예정 수집 시각 전 당일을 종료일로 넣지 않으며, 과거 기록 부족을 정상으로 채우지 않음.

실제 30일 집계와 기본 urllib 요청의 HTTP 403 식별자 차이 재현은 [고도화 검증 결과](reviews/20261005_DevOps실습고도화_검증결과.md)를 따름. 2026-10-05 승인 후 새 고정 모니터 User-Agent가 포함된 이미지를 N100에 반입하고 실제 공개 probe 성공과 CronJob image-only 교체를 확인함. 기존 증적 원본·02:15 KST 일정은 보존했고 수동 수집 Job은 실행하지 않음. 다음 정기 수집 전체 성공은 확인 필요함. [운영 적용 결과](reviews/20261005_DevOps실습_운영적용결과.md)에 digest·증적 hash·검증 범위를 기록함.

1. 공개 Portal workflow의 최근 30일 성공·실패·누락을 수동 집계해 기준선을 기록함.
2. Prometheus retention을 변경하지 않고, 우선 7일 기준 K3s Portal·뉴스 수집 SLI를 관찰함.
3. 일일 증적 ConfigMap은 최근 30건을 보관하나 원시 30일 시계열을 대체하지 않음. 30일 기준선이 쌓인 뒤 월간 증적의 누락과 목표 산정 방식을 재검토함.
4. Portal HTTP 메트릭의 7일 기준선과 Prometheus target 상태를 확인한 뒤, 다른 서비스 적용 여부를 결정함.

### 2026-10-19 감사 읽기 권한·집계 실패·신선도 경계 보완

[조사·검증 결과](reviews/20261019_SLO감사보완_검증결과.md)를 기준으로 다음 변경을 준비함. 운영 적용 전에는 기존 이미지·권한·판정이 유지됨.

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

읽기 전용 검증기는 검증한 최신 보존 파일에 대해 `slo_observation_archive_latest_partial`을 제공함. 같은 접두사의 `latest_replica_unknown_samples`, `latest_search_unobserved`, `latest_news_unobserved`로 누락 범위를 구분함. 검색은 기존 시계열 보존 기준을 사용함. 구형 파일의 미수집 블록도 미관측으로 표시하며 파일이 없으면 최신 지표를 내보내지 않음.

매일 09:10 KST에 전날 UTC 기준 1,440개의 뉴스 관측 시점을 검증합니다. `ObservationArchiveCoveragePartial`은 검증 성공 상태에서 최신 파일의 경고 조건이 10분 지속되면 발생합니다.

- 복제본과 검색이 온전하고 뉴스의 단순 누락(`missing`)만 1~4개이면 `latest_minor_news_gap=1`로 표시합니다. 수집 작업은 종료 코드 0으로 끝나며 파일·로그의 `partial`과 `latest_partial=1`은 유지합니다. 백업 시간대 여부로 원인을 단정하지 않습니다.
- 하루 누적 5개 이상, 오래된 값, 출처 중복, 비정상 값이나 다른 항목의 결측은 기존 경고 대상입니다. 새 지표가 없는 구버전도 기존 판정을 따릅니다. 수집 작업의 경고 대상 결측은 종료 코드 2, 저장·입력 오류는 1입니다. 기존 실패 Job은 지우지 않습니다.
- 실시간 뉴스 필수 지표가 5분 연속 사라지면 별도로 `PortalObservationGap`이 발동합니다. 뉴스 수집 지연·실패, 무결성·날짜 누락·용량과 `KubeJobFailed` 경보는 유지합니다.
- 해제 시 검증 성공, 최신 보존 날짜, 미확인 누락 일수와 실제 결측 수를 함께 확인합니다. 후속 파일이 정상 또는 소량 누락이면 경보가 해제되며 과거 결측은 복원되지 않습니다.

운영 반영 시 새 수집 이미지 digest를 지정하고 의무 시작일·누락 확인 구간을 유지해 `slo-observation-health.py --render`로 렌더링함. 승인 후 relay 매핑, 새 불변 코드 ConfigMap과 검증기 Deployment 참조, 최신 지표 수집, PrometheusRule 순으로 확인함. 수집 CronJob은 검증기와 같은 이미지로만 교체하고 PVC·Helm·일정은 유지함. 복구할 때 이전 Rule과 수집·검증 이미지, Deployment의 코드 참조·SHA를 함께 복원하고 보존 파일은 유지함. Telegram 수신과 후속 완전 수집은 경보 등록과 별도로 확인함.

### 2026-12-26 N100 적용 확인

[PR #780](https://github.com/Len-Yoon/personal-server/pull/780)의 릴레이, 검증기 코드와 경보를 적용함. Prometheus에서 검증 성공 1과 최신 부분 결측 1을 함께 확인함. 당시 최신 보존일은 2026-12-25 UTC이며 복제본 상태 미확인 표본 425개, 뉴스 미관측 1, 검색 미관측 0으로 확인됨. 승인된 누락 구간 외 필수 일자 누락은 0일임. 이 수치는 해당 시점의 기록이며 현재 상태는 지표를 다시 조회해야 함.
