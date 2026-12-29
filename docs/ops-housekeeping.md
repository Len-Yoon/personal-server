# N100 운영 점검과 보존 정책

## 사용자 타이머 상태

| N100 사용자 타이머 | 설정 | 역할 |
|---|---|---|
| `ps-digest.timer` | 활성 | 오류·경고 요약 |
| `ps-retention.timer` | 활성 | 성공한 차량 백업 Pod 정리 |
| `ps-images.timer` | 비활성 | 로컬 실행 이미지 검사 |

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
- [주간 검사](../infra/k8s/tools/ops_images.py)는 personal-server와 monitoring의 실행 Pod의 고정 이미지와 초기화 이미지, Docker 5종의 실행 이미지 ID를 수집한다. 태그가 붙은 고정 참조는 같은 저장소와 digest의 로컬 이름을 조회한다. 태그만 있는 경우 같은 컨테이너 상태의 imageID와 저장소가 일치해야 한다. 중복 digest는 런타임별 한 번 검사한다. 미실행 CronJob과 다른 네임스페이스는 범위 밖이다. DB만 갱신한 뒤 네트워크가 차단된 Trivy에서 아카이브를 순차 검사한다. 호스트 소켓을 공유하지 않는다. 최신 결과만 남기며 종료 1은 검출, 2는 누락 또는 평가 불가이며 검출이 함께 있으면 2가 우선한다. missing은 조회·내보내기·검사 오류를 나타내며 목록 조회 자체가 실패하면 실제 이미지 수와 다를 수 있다. unassessed는 평가 결과가 없거나 자원 보호를 위해 보류한 이미지 수다. 두 값과 HIGH·CRITICAL을 모두 확인한다. 시각·누락·검출을 함께 확인하고, 검출 시 해당 digest의 로컬 상세 검사를 거쳐 업데이트를 검토한다. 자동 교체와 외부 전송은 하지 않는다. 강제 종료 후에는 상태 경로의 임시 아카이브 잔류 여부를 확인한다.
- Telegram 조회는 일시적인 통신 오류나 서버 오류에 한 번만 재시도한다. 요청 제한 시 최대 하루까지 대기해 폴링 경로의 보고가 지연될 수 있다. HTTP 알림 수신은 유지하며 sendMessage 자체에 재시도를 추가하지 않는다.

## 설치와 중지

설치 전 같은 이름의 유닛이 없는지 확인한다. 기존 코드·이미지·외부 상태를 기록하고, 해당 버전의 사용자 유닛을 검증한다. Trivy는 스크립트의 고정 digest로 사전 반입한다. 사용자 유닛은 Git 원본에서 LF로 추출하여 권한 0644로 설치하고 systemd-analyze --user verify로 검증한다. 5 GiB 이상의 여유 공간과 Docker, 제한된 K3s 권한을 확인한다. 승인된 유닛만 사용자 설정 디렉터리에 설치하고 daemon-reload 후 단발 검사와 조회 결과를 확인한 뒤 타이머를 활성화한다. 차량 정리는 삭제 승인이 필요한 동작이다.

중단 시 해당 타이머만 `systemctl --user disable --now ps-images.timer`와 같은 방식으로 끈다. 진행 중인 서비스와 임시 파일 정리를 확인하고 이전 유닛과 코드로 복원한다. 로그와 검사 결과는 Git에 넣지 않는다. 관측 경보 변경 순서는 [SLO 기준](slo-baseline.md), 설정 경고 처리는 [정적 검사](security-hardening.md)를 따른다.

## 이미지 검사 자원 제한과 보류 조건

검사 대상이 누락되거나 패키지 평가 결과가 없으면 안전 여부를 판단할 수 없습니다. 검사 컨테이너는 CPU 0.75개와 메모리 896 MiB로 제한하며 추가 스왑을 사용하지 않습니다.

대형 이미지 검사는 디스크·메모리 대기를 늘려 관리 API와 서비스 응답에 영향을 줄 수 있습니다.

N100 주간 검사에서는 Grafana와 Prometheus 본체를 내보내기 전에 보류하고 결과에 large_image를 남긴다. 이 두 이미지는 별도 여유 환경에서 동일 digest를 확인해야 한다. 다른 이름으로 저장된 이미지도 런타임 표시 크기가 200 MiB를 넘으면 보류한다. DB 다운로드 전, 각 이미지 검사 직전과 내보내기 직후에 가용 메모리가 1.5 GiB 미만이거나 Linux PSI의 메모리 또는 I/O 전체 정지 비율이 최근 10초 평균 5% 이상이면 남은 검사를 보류한다. 이미지 사이에 10초 간격을 둔다. 이미 실행 중인 개별 검사에는 이 기준을 실시간으로 적용하지 않는다. 보류가 있으면 서비스 종료 2와 타이머 활성 상태를 구분하며, 주간 실행이 끝나도 전체 검사 통과로 해석하지 않는다.
