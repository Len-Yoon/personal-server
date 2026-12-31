# Book K3s 이미지 교체·원복 파일럿

현재 도구는 신규 개발 후보이며 실제 N100 적용·자동 배포 활성화·실데이터 원복이 아니다. [N100 운영 참조](operations-reference.md)와 [저장소 운영 보호 기준](../AGENTS.md)을 따른다. 기존 Compose 자동배포 정책과 K3s 부트스트랩, 백업 타이머는 변경하지 않는다.

## 대상과 배제 범위

`book-memo`의 K3s `personal-server` 네임스페이스에서 단일 writer Deployment가 `Recreate`, replica 1, `imagePullPolicy: Never`, `/ready` 및 `/health` HTTP probe를 유지하는 경우만 지원한다. 앱 이미지 한 필드만 교체한다. Portal의 연속성 배포, YouTube/뉴스/거래, 스케줄러, Service/PVC/Secret/Caddy/Tunnel, 이미지 import/삭제, DB migration 및 복구는 대상이 아니다. `Recreate`이므로 교체 시 일시 중단이 있을 수 있다. 무중단 배포 도구가 아니다.

운영 대상의 정확한 승인 커밋, 해당 CI와 독립 검토 성공, OCI 이미지 digest·AMD64 반입 검증, 데이터·스키마의 역호환성과 복구점, 실행·원복 시간 예산을 먼저 대조해야 한다. 이 도구는 이미지와 선언을 새로 생성하지 않으며 해당 외부 승인·검증 결과를 자동 증명하지 않는다. 운영 적용은 별도 승인 뒤 **N100의 기존 관리 사용자**가 실행한다. 운영 창과 기존 backup-sequence lock을 공유하므로 다른 계정이나 임의의 kubeconfig로 실행하지 않는다.

컨테이너의 개별 환경 변수는 없거나 `PORTAL_CONTINUE_TOKEN` 하나가 `portal-continue-auth` Secret의 같은 이름의 키를 참조해야 한다. 평문 값, 다른 참조, 추가 변수는 차단한다. 도구는 Secret 값을 읽지 않으며 이미지 교체와 원복 동안 기존 참조를 보존한다.

`source_drift`가 발생하면 미추적 파일을 포함한 작업 트리와 승인된 커밋을 확인한다. 운영 파일을 지우거나 검사에서 제외하지 않는다. 필요한 경우 같은 관리 계정에서 검증된 원격의 별도 깨끗한 `main` 체크아웃을 사용하고 HEAD와 origin/main을 승인 커밋에 대조한다.

## 작업 순서

다음 명령은 별도 승인된 대상의 실제 실행 예시다. 현재 저장소에서는 아직 실행하지 않았다. `--inspect`와 기본 `--plan`은 K3s/Compose 상태와 이미지 및 HTTP 응답을 읽기만 하며, `--apply`만 Deployment 변경을 수행한다. 초기 검사 단계에서도 실제 접근은 분리된 승인 범위 안에서만 수행한다.

1. [SLI·SLO 기준](slo-baseline.md)의 원본 Portal 표본을 같은 대상 클러스터에서 제한된 읽기 전용 방식으로 수집한다. 검토 대상 파일을 비공개 경로에 둔다. 합성/테스트·다른 클러스터 파일을 운영 배포에 사용하지 않는다. Portal 준비 표본은 Book 자체의 가용성이나 업무 기능 SLO가 아니라 파일럿 배포의 제한적인 전역 안전 신호다.
2. 대상 이미지와 실제 직전 이미지를 기존 검증된 절차로 **이미 반입한** 상태에서 아래와 같이 계획 초안을 작성한다. 기존 `main`과 검증 커밋이 정확히 일치해야 한다. 계획 및 원본 증거는 저장소 밖의 개인 전용 경로에 보관한다. `umask`로 새 파일 권한을 제한한다.

```sh
umask 077
python3 infra/k8s/tools/book-memo-image-release.py --inspect \
  --context '<승인된 로컬 K3s 컨텍스트>' \
  --target-image 'docker.io/library/personal-server-book-memo@sha256:<승인 다이제스트>' \
  --slo-input '/private/reviewed-portal-grid.json' > /private/book-image-plan.json
```

3. 생성된 계획의 `repo_commit`, 현재·목표 이미지, Kubernetes 클러스터·namespace·Deployment·PVC·PV·Service·노드 UID, 선언 해시와 SLO 입력 SHA256을 검토한다. NS/PVC/PV/Service/Deployment 식별자를 실제 승인 자료와 대조한다. 이 값들은 운영 비공개 증적이며 공개 Git이나 채팅에 올리지 않는다. 검토자가 별도 근거로 (a) 데이터 또는 앱 스키마 변경 없이 기존 이미지로 복귀 가능한지, (b) 실제 같은 승인 클러스터에서 수집한 해당 Portal 원본인지 확인한 경우에만 `reviewed_rollback_compatible`과 `reviewed_slo_same_context`를 각각 `true`로 바꾼다. 불명확하면 변경하지 않는다. 입력 해시는 파일 내용을 바꿔 끼우는 것을 방지하지만 출처를 암호학적으로 인증하지 못하므로 이 출처 확인이 필수다.
4. 기본 모드는 변경하지 않고 사전 확인한다. 게이트도 함께 검사하려면 `--slo-input`을 지정한다. 읽기 상태가 달라지거나 게이트가 보류하면 적용하지 않는다.

```sh
python3 infra/k8s/tools/book-memo-image-release.py \
  --plan /private/book-image-plan.json --slo-input /private/reviewed-portal-grid.json
```

5. 필요한 운영 승인과 해당 커밋 CI를 확인한 뒤에만 다음 단계로 진행한다. 기존 운영의 02:00–04:00 KST 보호 시간과 원복 여유를 위해 01:30–04:00에 시작하지 않는다. journal은 이미 존재하는 권한 0700 개인 디렉터리의 새 파일이어야 한다(기존 파일 덮어쓰기 없음). 파일에는 UTC 시각, 전이 상태와 digest·사양 해시를 저장하며 Secret 데이터나 출력 원문은 기록하지 않는다.

```sh
python3 infra/k8s/tools/book-memo-image-release.py \
  --plan /private/book-image-plan.json --slo-input /private/reviewed-portal-grid.json \
  --journal /private/book-image-release.jsonl --apply
```

## 적용·실패 경계

- 루프백 K3s API 컨텍스트, 승인 계획의 UID와 PV-claim 소유·단일 AMD64 노드·Service의 현재 사양, root 소유 runtime marker, Compose writer 부재, 다른 비종료 PVC 소비자 부재, 단일 Deployment/ReplicaSet/Pod 소유 관계, 현재 digest와 Ready 상태를 확인한다. 별도 운영자나 모든 임의 writer를 봉쇄하는 분산 잠금은 아니므로 승인된 관리 작업을 동시 실행하지 않는다.
- 기존 backup-sequence lock을 비차단 방식으로 잡고 적용/원복 동안 유지한다. 기존 순차 백업과 충돌하면 진행하지 않는다. 실제 예약·수동 작업의 전체 활성화 상태를 증명하지 못하므로 운영자는 다른 독립 작업도 중지/유휴임을 확인한다.
- SLO 증거 바이트의 검토 해시를 재대조하고 고정된 `slo-release-gate.py`를 제한 시간 안에 실행한다. exit 0만 변경 허용이다. 외부 명령·custom gate·예외 override는 없다. 게이트가 통과해도 별도 운영 승인이나 배포 대상의 업무 검증을 대체하지 않는다.
- PATCH는 UID, resourceVersion, generation 및 직전 image의 JSON Patch `test`를 선행하고 이미지 경로 한 곳에만 `replace`를 사용한다. 충돌·변경된 spec/UID·알 수 없는 응답을 무시하지 않는다. `kubectl apply`, `rollout undo`, 강제 재시작, Secret/PVC/DB 쓰기는 수행하지 않는다.
- 성공은 정확한 예상 generation과 spec, 실제 Pod의 owner와 digest, Ready·available 상태, 단일 writer를 확인하고, 해당 Pod의 Kubernetes API proxy를 통한 read-only `/health`·`/ready`, 실제 Portal 및 Book 공개 `/health` 세 번(10초 사이)에 통과한 상태다. 이 검사에는 저장 기능·전체 서비스 경로의 업무 트랜잭션 또는 운영 데이터 복구가 포함되지 않는다. API proxy가 금지된 환경에서는 우회하지 않고 차단된다.
- 변경 응답이 성공으로 확인되었으나 준비 상태/health 검사가 실패한 경우, 예상한 목표 generation·spec 및 보호 리소스의 일치, Deployment의 목표 generation 관측, 이전·그 외 비대상 ReplicaSet의 desired/actual replica 0과 scale generation 관측이 증명되고 **이전 이미지의 비종료 Pod(종료 진행 중 포함)가 모두 없을 때만** 정확히 이전 이미지 digest로 단일 CAS 원복한다. 이전 ReplicaSet으로 돌아갈 때 종료 중인 기존 writer와 교체 writer가 겹칠 수 있으므로 이전 writer가 남아 있거나 controller가 아직 이전 ReplicaSet을 0개로 전환하지 않았으면 수동 확인으로 전환한다. namespace 내 여러 리소스 조회는 하나의 원자적 잠금이 아니므로 외부 관리자의 동시 조작을 막는 fencing 도구가 아니다. 새 writer의 존재를 강제 종료하거나 데이터를 되돌리지 않는다. 원복도 동일한 준비/health 조건을 만족해야 한다. 외부 네트워크 상태가 불명확해도 성공으로 표시하지 않는다.
- 변경 응답이 실패하거나 유실된 경우 현재 상태를 읽어 `target_observed`, `prior_observed`, `drift_observed` 또는 `unknown`으로 남기고 멈춘다. 이전 상태 관측만으로 늦은 API 변경이 없다고 증명할 수 없다. 자동 재시도·자동 원복이 없다. 프로세스/호스트 중단, 외부 동시 변경, 보호 상태 불명, 원복 검증 실패 역시 수동 확인 대상이다. journal과 실제 상태를 대조하기 전 재실행하거나 백업/배포를 계속하지 않는다.

| 결과 | 의미 |
|---|---|
| `CHECKED` | 읽기 사전 확인 성공. 배포하지 않음 |
| `VERIFIED` | 도구가 확인한 이미지 교체 및 정해진 health 조건 통과 |
| `ROLLED_BACK` (exit 1) | 목표 배포 실패, 직전 이미지로 원복 및 health 확인 |
| `BLOCKED_OR_UNRESOLVED` (exit 1) | 변경 전 차단 또는 미확정 전이. journal과 실제 상태를 대조해야 함 |

## 시험

`python3 -m unittest discover -s tests -p test_book_memo_image_release.py`는 가짜 Kubernetes 어댑터로 읽기 모드, CAS 이미지 변경, 준비·health 실패 원복, 외부 drift, 불확정 PATCH 응답, 보호 UID, gate 차단, 다중 claim 소비자와 원복 검증 실패를 검사한다. 테스트는 실제 kubeconfig, 네트워크, Secret, 운영 DB를 사용하지 않는다. CI 및 격리 클러스터 검증, 실제 정상·실패 배포 증거, 운영 적용은 별도 단계이며 이 파일의 저장만으로 완료 처리하지 않는다.
