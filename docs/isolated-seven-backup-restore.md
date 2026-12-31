# 독립 장비 7종 암호화 백업 복원 검증

[N100 재구축 런북](20261203_N100_재구축_런북.md)의 데이터 복원 단계를 반복 가능한 오프라인 검사로 분리한다. 기존 [월간 안전 복구 훈련](recovery-drill.md)은 백업 성공 증적·알림·Pod 복구를 확인하는 별도 범위다. 저장소의 이 기능은 기존 02:30 백업이나 실서비스를 변경하지 않는다.

## 복원 범위와 준비

- N100과 독립된 Linux 장비/VM의 검증된 저장소 checkout에서 실행한다. 필요한 도구는 Python 3.12, `/usr/bin/age`, 사용자 네트워크 이름공간 및 충분한 `/dev/shm` tmpfs다. 복호화·검증·임시 DB 쓰기는 tmpfs만 사용한다. 민감한 자료를 보호하기 위해 복구 장비의 swap은 암호화하거나 미리 비활성화하고, 동시 복원 작업을 하지 않는다.
- 운영자의 승인된 백업 자료 및 성공 증적에서 **복호화하지 않은** 최신 사본 7개, 동일 사본의 ciphertext SHA-256, 각 완료 시각, tar 4종의 원본 트리 digest를 별도 장비에 읽기 전용으로 확보한다. 이 도구는 Drive 인증, 다운로드, 운영 PVC 접근, 백업 생성·삭제·갱신을 하지 않는다.
- 입력 디렉터리는 별도 계정이 쓸 수 없는 소유자 `0700`의 실제 절대 경로로 준비한다. 각각 파일 권한은 `0400` 또는 `0600`이고 symlink를 사용하지 않는다. 최신 회차가 모두 준비될 때까지 실행하지 말고, 실행 중에는 파일·manifest를 바꾸지 않는다. 실제 사본과 원본 증적의 대응 확인은 운영자 책임이며, 도구의 digest 검증은 증적의 진위나 온라인 원격 존재를 보증하지 않는다.
- age 복호화 수단을 기존 승인된 별도 비밀 보관소에서 검증 장비에 준비한다. 키 값은 명령행·환경변수·출력으로 공급하지 않는다. 기존 소유자 전용 일반 파일을 `--identity`로 지정한다. 외부 플러그인 실행을 피하기 위해 `AGE-SECRET-KEY-1` 형식의 단일 native identity만 허용한다(주석·빈 줄 제외). 새로운 자격 증명 생성이나 복제는 이 절차에 포함되지 않는다.

| 백업 | 스테이징에서 고정할 파일명 | 실제 오프라인 검사 |
|---|---|---|
| Portal | `portal.tar.age` | 원본 manifest·파일/상태 트리 digest·HomeOps DB 무결성과 scratch 쓰기/롤백 |
| 책 메모 | `book-memo.tar.age` | 트리 digest·책 DB 무결성·책 테이블·scratch 쓰기/롤백 |
| 유튜브 메모 | `youtube-memo.tar.age` | 트리 digest·메모 DB 무결성·영상 테이블·scratch 쓰기/롤백 |
| 뉴스 | `crawler-worker.tar.age` | 트리 digest·뉴스 JSON schema·기존 SQLite 검사 |
| 차량 관리 | `car-care.sqlite3.age` | 기존 차량 DB 스키마·무결성 및 scratch 쓰기/롤백 |
| 거래 원장 | `trade-results.json.age` | 기존 원장 복원 검증기, 거래 보고서와 scratch 쓰기 대조 |
| HomeOps 실행기 | `homeops-executor.sqlite3.age` | 기존 원장 복원 검증기, 스키마·상태 수·내용 대조 및 scratch 쓰기/롤백 |

모든 ciphertext는 스테이징 사본에서 하나씩 private tmpfs로 복사하며 기대 digest와 일치한 바이트만 복호화한다. Portal 이외의 tar도 일반 파일·디렉터리, 중복·경로 탈출 방지, 크기와 항목 수 한도를 검증한 뒤 복원한다. 실행기는 `--go` 시 `/usr/bin/unshare -Urn`으로 격리 프로세스를 생성한다. 이름공간 변경 전 열어둔 descriptor와 현재 이름공간의 실제 inode가 다른지 확인하므로 PID1의 namespace 조회 권한이나 선언적 플래그에 의존하지 않는다. 새로운 네트워크 이름공간에 loopback 외 인터페이스가 있거나 tmpfs 여부를 확인하지 못하면 시작하지 않는다. 서비스별 단계 한도는 300초이며 7종 순차 복원이다. 서비스별 65 MiB~2 GiB의 크기 한도에 맞아야 하고, ciphertext와 plaintext, 복원본의 일시 공존에 충분한 여유 메모리가 필요하다. 공간·시간이 부족하면 실패로 처리하며 다른 저장소로 평문을 이동하지 않는다.

## 입력 manifest

[HomeOps 성공 증적](20261203_HomeOps_독립백업_준비.md#성공-증적-확인)의 `ciphertext_sha256`을 같은 날짜의 Drive 사본과 대조한 뒤 `sha256:`을 붙여 `homeops-executor.artifact_digest`에 넣는다. 해시가 없는 과거 로그는 당시 암호문과의 일치 근거로 사용할 수 없다.

`manifest.json`에는 비밀값·평문 사용자 데이터·운영 서버 주소를 넣지 않는다. 이 예시의 문자열 자리표시자는 실행용 값이 아니다. 각 digest는 해당 성공 백업의 실제 `sha256:` 접두사와 64자리 소문자 16진수를 기록한다. 시각은 시간대가 포함된 UTC의 `YYYY-MM-DDTHH:MM:SSZ` 형식이다. tar 4종의 `source_digest`는 암호화된 파일 digest와 달리 원본 백업 트리의 digest를 기록한다. 나머지 DB·원장은 기존 서비스별 검증기가 형식·내용을 확인하기 때문에 별도 `source_digest` 필드를 만들지 않는다.

```json
{
  "schema_version": 1,
  "backups": {
    "portal": {"artifact_digest": "sha256:<ciphertext digest>", "source_digest": "sha256:<tree digest>", "backup_completed_at": "<actual UTC timestamp>"},
    "book-memo": {"artifact_digest": "sha256:<ciphertext digest>", "source_digest": "sha256:<tree digest>", "backup_completed_at": "<actual UTC timestamp>"},
    "youtube-memo": {"artifact_digest": "sha256:<ciphertext digest>", "source_digest": "sha256:<tree digest>", "backup_completed_at": "<actual UTC timestamp>"},
    "crawler-worker": {"artifact_digest": "sha256:<ciphertext digest>", "source_digest": "sha256:<tree digest>", "backup_completed_at": "<actual UTC timestamp>"},
    "car-care": {"artifact_digest": "sha256:<ciphertext digest>", "backup_completed_at": "<actual UTC timestamp>"},
    "trade-results": {"artifact_digest": "sha256:<ciphertext digest>", "backup_completed_at": "<actual UTC timestamp>"},
    "homeops-executor": {"artifact_digest": "sha256:<ciphertext digest>", "backup_completed_at": "<actual UTC timestamp>"}
  }
}
```

## 실행·정기 검증

다음은 독립 복구 장비에서 실행하는 예시이며 실제 경로를 전달한다. `--go`가 없으면 metadata·파일 형식·소유권·시간 경계를 확인하는 사전 검사만 수행한다. 성공 표기는 `preflight_ready_not_restored`이며 암호화 데이터의 digest 확인이나 복원 성공이 아니다.

```sh
python3 -I -B infra/k8s/tools/isolated-seven-backup-restore.py \
    --staging /absolute/private/staged-backups

python3 -I -B infra/k8s/tools/isolated-seven-backup-restore.py \
    --staging /absolute/private/staged-backups \
    --identity /absolute/private/age-identity --mode periodic --go
```

정기 검증은 기본 `periodic` 모드에서 백업별 완료 시각이 현재보다 미래이면 거절하고 48시간을 초과하면 해당 단계가 실패한다. 이는 보수적인 **사본 최신성** 검증 기준이지 실제 RPO 보장이 아니다. 장기 보존본 복구 연습에 한해서 `--mode rehearsal`을 명시할 수 있으며, 이때 오래된 사본의 복원 성공과 `backup_fresh: false`를 구분한다. 사용자 namespace를 금지한 커널 또는 unit 정책에서는 launcher가 실패하며, 네트워크 격리·tmpfs가 없는 환경에는 우회 옵션이 없다.

stdout에는 개인정보·경로·CLI 출력을 포함하지 않는 JSON 결과 한 건을 출력한다. `status: success`와 7개 `restored_and_verified`가 동시에 있어야 7종 복원 검증 성공으로 처리한다. 단계별 UTC 시작·종료, monotonic 기준 복구 단계 경과 초, 백업 경과 시간 및 성공/실패를 구분한다. 실패는 종료 코드 1이며 stale·복호화 오류·검증 오류를 성공으로 기록하지 않는다. 각 단계는 독립된 임시 공간을 사용하고 종료 뒤 정리한다. 비정상 프로세스/호스트 종료 때 물리 메모리와 swap을 보호하는 장비 정책은 별도로 필요하다.

주 1회 반복 실행은 독립 장비에서 최초 수동 성공과 별도 운영 승인을 얻고, 매회 48시간 이내 백업과 대조된 증적을 스테이징할 수 있을 때만 설정한다. N100의 스케줄러는 수정하지 않는다. 예를 들어 아래처럼 별도 장비의 전용 systemd unit으로 등록할 수 있으나, 이 저장소는 해당 파일을 설치·활성화하지 않는다. 경로와 권한을 대조한 뒤 운영자가 설치한다. systemd 자격 증명은 미리 승인·준비된 identity만 연결한다.

```ini
# isolated-seven-backup-restore.service (예시, 기본 비활성)
[Unit]
Description=Independent staged backup restore verification

[Service]
Type=oneshot
User=dr-verifier
UMask=0077
PrivateNetwork=yes
PrivateTmp=yes
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=/dev/shm
LoadCredential=age-identity:/absolute/approved/private/age-identity
ExecStart=/usr/bin/python3 -I -B /absolute/verified/checkout/infra/k8s/tools/isolated-seven-backup-restore.py --staging /absolute/private/staged-backups --identity %d/age-identity --mode periodic --go
TimeoutStartSec=45min
```

```ini
# isolated-seven-backup-restore.timer (예시, 기본 비활성)
[Unit]
Description=Weekly independent staged backup verification

[Timer]
OnCalendar=Sun *-*-* 10:30:00 Asia/Seoul
Persistent=false
Unit=isolated-seven-backup-restore.service

[Install]
WantedBy=timers.target
```

작업 계정 소유권, credential 권한, tmpfs 여유, staging 최신성, 승인된 설치 범위를 먼저 확인하고 격리된 수동 service 실행이 성공하는지 확인한 이후에만 별도로 timer 활성화를 결정한다. 기존 N100과 같은 계정·스토리지·Tunnel·외부 API·자동매매 프로세스는 사용하지 않는다. 정기 실행 실패는 해당 unit의 실패 상태와 JSON의 `failed` 단계를 운영자가 확인한다. 외부 발송이나 N100 자동복구 동작을 추가하지 않는다.

## 전체 N100 복구 시간과 본 도구의 구분

현재 도구의 전체 elapsed는 **준비된 사본에서 7종 데이터를 복원 검증한 시간**만 의미한다. 운영 장비 상실 시점부터 서비스 공개까지 측정하는 전체 RTO로 합산할 수 없다. 출력은 의도적으로 `full_host_rto: not_measured`, `rpo: not_measured`를 유지한다. 최신성 시간도 실제 데이터 손실량이라고 주장하지 않는다.

전체 재해복구 훈련의 남은 순서는 실제 독립 장비 확보 → 기반 설치 → 승인된 코드 bundle·이미지·비밀 자료 복구 → 격리 PVC/볼륨과 서비스 기동 → 로그인·기능 검증 → 격리 ingress 및 스케줄러 검증이다. 실제 공개 전환은 기존 N100 쓰기 주체와 자동 작업을 확실히 차단하고 별도 운영 승인 후에만 수행한다. [재구축 런북](20261203_N100_재구축_런북.md)의 단계별 성공 조건·자격 증명 경계·재시작과 운영 공개 전환 조건을 따라야 한다.

이 전체 절차에서 손실 경계와 각 단계 시작·종료·복원 완료 시각을 기록하고, 손실 경계에 대응하는 실제 복원점으로 RPO를 측정한다. 단계별 성공/실패·실제 기능 확인을 포함한 독립 훈련만이 전체 RTO 근거가 된다. 본 자료와 스크립트만으로 실제 장비 복구·운영 데이터 복원·공개 서비스 전환을 수행했다고 기록하지 않는다.

합성 회귀 테스트:

```sh
python3 -m unittest tests.test_isolated_seven_backup_restore
```
