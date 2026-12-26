# N100 과부하 사전 경보와 재시작 분석

## 알림 경계

| Telegram 표시 | 입력과 판정 | 누락·오류 시 동작 | 저장 범위 |
|---|---|---|---|
| 메모리 사전 경보 | 가용량 15% 미만 또는 최근 5분 메모리 전체 대기율 2% 초과가 5분 지속 | PSI가 없어도 가용량 비교 가능 | 기존 장애 분류 코드만 저장하고 PSI는 실시간 표시 |
| 디스크 입출력 사전 경보 | 최근 5분 입출력 전체 대기율 10% 초과가 5분 지속 | PSI가 없으면 대기율은 확인 필요 | 기존 장애 분류 코드만 저장하고 PSI는 실시간 표시 |
| 스왑 급증 사전 경보 | 5분 전보다 스왑 사용량이 256 MiB 넘게 증가한 상태가 2분 지속 | 두 시점의 총량이 다르거나 스왑 비활성·표본 누락 시 판정 제외 | 기존 장애 분류 코드만 저장 |
| Portal 응답 지연 사전 경보 | 최근 5분 `GET /health` 요청이 20건 이상이고 0.5초를 초과한 비율이 10%를 넘는 상태가 2분 지속 | 표본 부족 또는 버킷 전체 누락 시 판정 제외 | 기존 장애 분류 코드만 저장 |
| 반복 재시작의 마지막 종료 | 기존 PodRestartIncrease 발생 시점에 같은 namespace·Pod·UID·컨테이너의 15분 내 종료 사유와 종료 코드 | 오래된 기록·미래 시각·다른 UID·미지원 사유는 원인 확인 필요 | 종료 상세는 전송 중에만 사용 |

PSI 전체 대기율은 실행 가능한 작업 모두가 해당 자원을 기다리며 멈춘 시간의 비율이다. Linux 노드 관측 범위에 한정되며 Windows C: 잔여 공간은 기존 용량 경보가 담당한다. 초기 임계값은 운영 추세와 오탐 건수를 확인한 뒤 조정한다.

[경보 규칙](../infra/k8s/monitoring/n100-pressure.yaml)은 1분마다 평가한다. 네 사전 경보는 지표 수집이 끊겨도 해제될 수 있다. Telegram은 경고 해제 시각과 수집 상태 확인 안내를 표시한다. 이전 릴레이로 되돌려도 이력을 읽을 수 있도록 CPU·메모리·디스크 용량·재시작 코드만 저장한다. 재시작 경보는 기존 15분간 3회 초과 기준을 유지한다. 재시작 증가와 마지막 종료 시각을 모두 확인하며 마지막 종료가 이전 재시작의 원인까지 설명하지는 않는다. OOMKilled는 메모리 부족 종료를 의미하며 종료 코드 137만으로 원인을 판정하지 않는다. 원본 로그, 라벨 값과 자유 형식 메시지는 전송하지 않는다. 자동 재시작이나 리소스 조정은 수행하지 않는다.

스왑은 Linux 노드의 가용 스왑 감소량으로 순증가를 계산한다. 사용량이 높은 채로 유지되면 급증 경보는 해제될 수 있다. Portal은 응답 시간 히스토그램의 `+Inf`와 `0.5` 버킷 증가량으로 전체 요청과 0.5초 이내 요청을 추정한다. 앱 내부 처리 시간만 측정하며 외부 연결 지연은 포함하지 않는다. 일반 요청의 장기 추세를 비교하는 [PortalLatencyRegression](../infra/k8s/monitoring/operations-insights.yaml)과 별도로 평가한다.

## 적용 전후 확인

1. [노드 수집기](../infra/k8s/monitoring/node-exporter.n100.yaml)의 pressure 수집 설정과 새 릴레이 이미지를 확인한다. 운영 적용 전 기존 규칙과 이미지 식별자를 확보한다. 승인 후 [릴레이 갱신 도구](../infra/k8s/tools/sre-telegram-update.sh)로 새 이미지의 사전 점검과 갱신을 마친 뒤 규칙을 적용한다.
2. 승인된 적용 후 Prometheus에서 `up{job="node-exporter"}`, `node_memory_MemAvailable_bytes`, `node_pressure_memory_stalled_seconds_total`, `node_pressure_io_stalled_seconds_total`의 최신 표본을 확인한다. 스왑은 `node_memory_SwapTotal_bytes`와 `node_memory_SwapFree_bytes`, 응답 시간은 `portal_http_request_duration_seconds_bucket{namespace="personal-server",method="GET",route="/health"}`의 두 버킷을 대조한다. 대기율은 각각 카운터의 5분간 초당 증가율에 100을 곱한 값이다.
3. monitoring 네임스페이스의 n100-pressure 규칙 평가 오류와 기존 sre_telegram 경로를 확인한다. 재시작 발생 시 kube-state-metrics의 재시작 횟수와 마지막 종료 시각·사유·코드를 대조한다. 운영에서 부하나 재시작을 유발하지 않는다.
4. 문제가 생기면 n100-pressure 규칙을 직전 버전으로 복원하고 릴레이 이미지를 이전 버전으로 되돌린 후 기존 경보와 수집 상태를 확인한다.
