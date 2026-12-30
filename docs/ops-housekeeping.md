# N100 운영 점검과 보존 정책

## 사용자 타이머 상태

| N100 사용자 타이머 | 설정 | 역할 |
|---|---|---|
| `ps-digest.timer` | 활성 | 오류·경고 요약 |
| `ps-retention.timer` | 활성 | 성공한 차량 백업 Pod 정리 |
| `ps-images.timer` | 활성 | 로컬 실행 이미지 검사 |

결과 파일만으로 정기 실행 여부를 판단하지 않습니다. `systemctl --user list-timers --all`에서 타이머별 최근 실행과 다음 예약을 확인합니다. GitHub의 [저장소 검사](security-hardening.md)와 실행 대상·검증 범위가 다릅니다. 아래 표의 시각은 설정된 일정입니다. `ps-retention`의 14일 기준은 성공 Pod에만 적용합니다. [차량 자체 감시기](operations-reference.md#차량-db-백업과-자동-보관)는 30일이 지난 성공 Pod와 완료 저널 쌍을 한 번에 최대 1개 정리합니다.

[사용자 유닛](../infra/k8s/ops/ps-digest.service)은 승인 후 N100의 WSL 사용자 systemd에만 설치한다. 기존 백업 실행 시각과 실습용 Loki는 그대로 둔다. WSL이 꺼진 동안은 수집되지 않으며 다시 켜도 누락 구간은 채우지 않는다. 명령은 프로젝트 루트에서 실행한다.

| 사용자 타이머 | 실행 시각 | 대상과 결과 |
|---|---|---|
| ps-digest | 매 10분 경계 30초 후 | 직전 10분의 오류·경고 요약을 로컬에 최대 7일 보관 |
| ps-retention | 매일 한국 시각 05시 40분 | 차량 백업 완료 후 14일이 지난 성공 Pod를 오래된 날짜순 최대 5개 정리 |
| ps-images | 일요일 한국 시각 14시 15분 | 실행 이미지별 HIGH·CRITICAL 건수와 누락 여부를 로컬에 기록 |

## 조회와 진단

```sh
systemctl --user list-timers 'ps-*'
python3 -I -B infra/k8s/tools/ops_digest.py --service portal-web --hours 24
python3 -I -B infra/k8s/tools/car-pod-retention.py
cat ~/.local/state/personal-server-ops/images.json
journalctl --user -u ps-images.service -n 5 --no-pager
```

- [로그 집계](../infra/k8s/tools/ops_digest.py)는 앱 Deployment 6개와 Telegram relay, Docker 서비스 5개를 대상으로 한다. 서비스당 최근 500줄, K3s는 최대 128 KiB를 읽고 UTC 시각과 키워드로 분류한다. 로그 원문은 저장하지 않는다. 키워드 오탐, 교체 전 Pod와 다른 복제본의 누락이 가능하다. 부분 수집은 partial, 조회 실패는 missing, 실행되지 않은 시각은 행 자체가 없다. 종료 2는 불완전한 수집이다. 파일은 다음 수집 시 정리된다.
- [차량 Pod 정책](../infra/k8s/tools/car-pod-retention.py)은 기본 조회 전용이다. 적용 시에만 --apply를 붙인다. 네임스페이스·이름·날짜·라벨·이미지·명령·종료 코드와 소유 관계를 재확인하고 같은 UID에만 삭제를 요청한다. 삭제한 Pod와 그 로그는 되돌릴 수 없다. 실패·실행 중 Pod, 백업 데이터, 완료 증적, PVC는 유지한다.
- [주간 검사](../infra/k8s/tools/ops_image_audit.py)는 personal-server와 monitoring의 실행 Pod의 고정 이미지와 초기화 이미지, Docker 5종의 실행 이미지 ID를 수집한다. 태그가 붙은 고정 참조는 같은 저장소와 digest의 로컬 이름을 조회한다. 태그만 있는 경우 같은 컨테이너 상태의 imageID와 저장소가 일치해야 한다. 중복 digest는 런타임별 한 번 검사한다. 미실행 CronJob과 다른 네임스페이스는 범위 밖이다. DB만 갱신한 뒤 네트워크가 차단된 Trivy에서 아카이브를 순차 검사한다. 호스트 소켓을 공유하지 않는다. 종료 1은 검출, 2는 누락·비교 불가 또는 평가 불가이며 검출이 함께 있으면 2가 우선한다. missing은 조회·내보내기·검사 오류를 나타내며 목록 조회 자체가 실패하면 실제 이미지 수와 다를 수 있다. unassessed는 평가 결과가 없거나 자원 보호를 위해 보류한 이미지 수다. 두 값과 HIGH·CRITICAL을 모두 확인한다. 시각·누락·검출을 함께 확인하고, 검출 시 해당 digest의 로컬 상세 검사를 거쳐 업데이트를 검토한다. 자동 교체와 외부 전송은 하지 않는다. 강제 종료 후에는 상태 경로의 임시 아카이브 잔류 여부를 확인한다.
- Telegram 조회는 일시적인 통신 오류나 서버 오류에 한 번만 재시도한다. 요청 제한 시 최대 하루까지 대기해 폴링 경로의 보고가 지연될 수 있다. HTTP 알림 수신은 유지하며 sendMessage 자체에 재시도를 추가하지 않는다.

## 릴레이 오류 구분

`sre-telegram-relay`에서 `failed_count=0`인 정상 공개 점검은 오류에서 제외한다. 실패한 서비스 수는 `failed_probes`로 센다. Telegram 수신 조회 요청 실패와 조회 주기 실패는 각각 `poll_request_failures`, `poll_cycle_failures` 경고다. 발송 요청 실패와 최종 전달 실패는 `send_request_failures`, `delivery_failures` 오류다. 한 사건에서 여러 줄이 나올 수 있으므로 합계를 미전송 메시지 수로 해석하지 않는다. 기존 7일치 기록은 다시 분류하지 않는다.

## Grafana Prometheus 플러그인 출시 알림

매주 일요일 14:15 KST에 `ps-images.service`가 이미지 검사 직전에 [버전 확인 도구](../infra/k8s/tools/ops_plugin_release.py)를 실행한다. 이 서비스를 수동으로 시작할 때도 알림이 활성화된다. 이미지 검사 스크립트만 직접 실행할 때는 발송하지 않는다.

- 실행 중인 Grafana의 번들 `prometheus/plugin.json`과 [공식 버전 목록](https://grafana.com/api/plugins/prometheus/versions)을 비교한다. 활성 Linux amd64 패키지가 있는 정식 버전 중 가장 높은 버전만 확인한다. Grafana 본체와 다른 플러그인은 대상에서 제외한다.
- 설치 버전보다 새 버전이 있으면 기존 SRE 릴레이의 Telegram 대화방에 현재·신규 버전과 공식 링크를 보낸다. 호환성과 보안 경고 해소 여부는 별도로 검증한다. 자동 설치나 재시작은 하지 않는다.
- 발송이 확인된 최고 버전은 `~/.local/state/personal-server-ops/prometheus-release.json`에 기록한다. 같은 버전이나 이전 버전은 다시 알리지 않는다. 전송 결과가 불확실하거나 기록이 실패하면 다음 검사에 재시도하므로 중복될 수 있다.
- 조회나 발송이 실패해도 이미지 검사는 계속한다. `journalctl --user -u ps-images.service -g prometheus_release`에서 `current`(최신), `sent`(발송), `already_sent`(기발송), `failed`(점검 실패), `unconfirmed`(전달 미확인)를 확인한다. 시간 초과 시 같은 서비스의 종료 기록도 확인한다.
- 프로젝트 루트에서 `python3 -I -B infra/k8s/tools/ops_plugin_release.py`로 발송과 상태 기록 없이 점검한다. `available`이면 새 알림 대상이다. 중지하려면 기존 서비스 정의로 복원하고 사용자 서비스 설정을 다시 불러온다. 타이머와 이미지 검사 기록은 유지한다.

## 주간 이미지 비교

`images.json`은 가장 최근 시도, `images-complete.json`은 마지막으로 비교까지 완료한 결과다. 검사 중단·목록 변경·누락·미평가 시 이전 비교 기준을 유지한다. `comparison_error`가 있으면 기준 파일을 확인하고 유효한 백업으로 복구한다. 검사 결과는 자동으로 외부에 보내지 않는다.

- 같은 이미지 digest에서 취약점 ID·패키지명·심각도의 지문별 건수를 비교한다. `new`는 새 검출, `existing`은 재검출, `absent`는 이번에 보이지 않은 건수다. DB 변경으로도 결과가 달라질 수 있다.
- 첫 검사나 교체된 이미지의 경고는 `baseline`으로 표시한다. 교체 전 이미지가 빠지면 `retired_images`가 증가하며 경고 해소로 계산하지 않는다. 패키지명과 검사 원문은 비교 보고서에 넣지 않는다.
- 운영 점검 승인 후 최신 DB로 다시 검사할 때는 프로젝트 루트에서 `python3 -I -B infra/k8s/tools/ops_image_audit.py --refresh-db`를 사용한다. 새 DB 검증이 실패하면 이전 DB를 유지하고 해당 검사는 미완료로 기록한다.

## 설치와 중지

설치 전 같은 이름의 유닛이 없는지 확인한다. 기존 코드·이미지·외부 상태를 기록하고, 해당 버전의 사용자 유닛을 검증한다. Trivy는 스크립트의 고정 digest로 사전 반입한다. 사용자 유닛은 Git 원본에서 LF로 추출하여 권한 0644로 설치하고 systemd-analyze --user verify로 검증한다. 이미지 검사는 10 GiB 이상, 나머지는 5 GiB 이상의 여유 공간과 Docker, 제한된 K3s 권한을 확인한다. 승인된 유닛만 사용자 설정 디렉터리에 설치하고 daemon-reload 후 단발 검사와 조회 결과를 확인한 뒤 타이머를 활성화한다. 차량 정리는 삭제 승인이 필요한 동작이다.

중단 시 해당 타이머만 `systemctl --user disable --now ps-images.timer`와 같은 방식으로 끈다. 진행 중인 서비스와 임시 파일 정리를 확인하고 이전 유닛과 코드로 복원한다. 로그와 검사 결과는 Git에 넣지 않는다. 관측 경보 변경 순서는 [SLO 기준](slo-baseline.md), 설정 경고 처리는 [정적 검사](security-hardening.md)를 따른다.

## 이미지 검사 자원 제한과 보류 조건

검사기는 CPU 0.5개와 메모리 768 MiB로 제한하며 추가 스왑을 사용하지 않는다. 한 번에 한 이미지씩 처리하고 검사 사이에 10초를 둔다. 런타임 표시 크기가 256 MiB를 초과하면 검증된 기존 패키지 목록만 사용한다. 해당 목록이 없는 Grafana 등은 내보내기 전에 large_image로 보류하고 별도 환경에서 같은 digest를 확인한다. 실제 아카이브의 절대 상한은 3 GiB다. 내보내기 중 8 MiB마다 쓰기를 동기화한다. 128 MiB 이상의 새 아카이브는 분석 전에 순서대로 읽는다. 내보내기·사전 읽기와 DB 복사는 초당 8 MiB 이내로 진행한다. 검사 컨테이너의 디스크 읽기와 쓰기는 각각 초당 24 MiB와 16 MiB로 제한한다.

가용 메모리가 2.5 GiB 미만이거나 디스크 여유가 10 GiB 미만이거나 Linux PSI의 메모리·입출력 전체 정지 비율이 최근 10초 평균 2% 이상이면 작업을 멈춘다. 2분 안에 회복되지 않으면 남은 검사를 보류한다. 전체 실행 제한은 75분이다. 결과의 incomplete, deferred, inventory_changed 또는 평가 불가 항목을 확인한다. 타이머가 활성 상태여도 검사 완료를 보장하지 않는다.

N100 사용자 전용 상태 경로의 sbom 디렉터리에 CycloneDX 패키지 목록과 무결성 확인값을 보관한다. 이미지와 검사기 digest가 같고 검증에 통과한 목록만 재사용한다. DB는 갱신 시각이 36시간 이내여야 한다. 새 DB는 내려받은 계층의 크기·해시와 파일 구성을 확인한 뒤 교체한다. 패키지 정보가 없거나 검사 결과가 비어 있으면 미평가로 기록한다.
