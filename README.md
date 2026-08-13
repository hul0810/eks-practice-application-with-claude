# eks-practice-application

EKS 실습을 위한 MSA 샘플 애플리케이션이다.

앱 자체가 목적은 아니다. **EKS 위에서 해볼 실습(GitOps 배포, 카나리, 관측성, IRSA, 오토스케일링)을 굴리기 위한 워크로드**로 만들었다. 비즈니스 로직은 최소한으로 두고, 실습에 필요한 요소(프로브, 메트릭, 트레이싱, 구조화 로그, 버전 노출, 서비스 간 호출)를 갖추는 데 집중했다.

## 레포 구성

실습 전체는 세 레포로 나눴고, **이 레포는 앱 코드와 Dockerfile, 이미지 빌드 CI만 담당**한다.

| 레포 | 역할 |
|---|---|
| [eks-practice-application-with-claude](https://github.com/hul0810/eks-practice-application-with-claude) (이 레포) | FastAPI 앱 3종, Dockerfile, ECR 빌드/푸시 워크플로우 |
| eks-gitops-with-claude | K8s 매니페스트 (Argo CD 감시 대상) |
| eks-terraform-practice-with-claude | EKS 클러스터/네트워크/Argo CD 등 인프라 |

배포 흐름: `이미지 빌드 → ECR push → GitOps 레포 image tag 갱신 → Argo CD 자동 동기화`

## 아키텍처

```
Client → gateway:8000 ─┬→ catalog:8001
                       └→ order:8002 → catalog:8001 (재고 검증)
                                     └→ SQS (order.created 이벤트)
```

| 서비스 | 포트 | 역할 |
|---|---|---|
| `gateway` | 8000 | 외부 진입점. 자체 로직 없이 각 서비스로 프록시 |
| `catalog` | 8001 | 상품 도메인. 다른 서비스를 호출하지 않는 leaf 서비스 |
| `order` | 8002 | 주문 도메인. 주문 생성 시 catalog로 상품 존재·재고를 확인한 뒤 저장 |

- 저장소는 인메모리다. Pod 재시작 시 seed 데이터로 리셋되는데, 롤링 업데이트 동작을 관찰하기 쉽게 하려고 의도한 선택이다.
- 주문 생성 시 SQS로 `order.created`를 발행한다. **IRSA / Pod Identity로 파드에 AWS 권한을 주는 실습**을 위한 장치이고, `SQS_QUEUE_URL`이 비어 있으면(로컬 기본값) 건너뛴다.

## 관측성

앱은 신호를 내보내는 것까지만 담당하고, 수집·시각화(LGTM 스택)는 인프라 레포가 처리한다. 각 신호를 따로 보는 게 아니라 **하나의 요청을 세 신호로 추적할 수 있게 만드는 것**이 목표였고, 그래서 코드 레벨에서 세 가지를 챙겼다.

| 신호 | 구현 | 코드에서 필요했던 것 |
|---|---|---|
| 메트릭 | `/metrics` (Prometheus) | — |
| 트레이싱 | OTel SDK → OTLP gRPC → Collector | httpx 자동 계측으로 `traceparent`를 전파해, `client → gateway → order → catalog`가 하나의 트레이스로 이어지게 함 |
| 로그 | structlog JSON → stdout | 모든 로그에 `trace_id` 삽입 → Loki에서 검색한 로그로 Tempo 트레이스로 이동 |

여기에 **Exemplar(Metrics → Trace)** 를 붙여, Grafana 지연 그래프의 점에서 그 요청을 만든 실제 트레이스로 넘어갈 수 있게 했다. 이건 라이브러리 기본 동작으로 안 돼서 `app/metrics.py`에서 직접 처리한 부분이다.

- 기본 메트릭 함수가 `observe()`에 exemplar를 넘기지 않아 → 동일한 메트릭 이름/라벨/버킷을 유지한 커스텀 메트릭 함수로 교체
- exemplar는 OpenMetrics 포맷에만 표현되는데 기본 `/metrics`는 `text/plain`만 내보내서 → Accept 헤더 기반 포맷 협상 추가
- 샘플링되지 않은 트레이스는 Tempo에 없으므로 → `trace_flags.sampled`를 확인해 그런 요청에는 붙이지 않음

## 버전 관리 / CI

서비스별 `services/{service}/app/VERSION`이 버전의 단일 진실 공급원이다. 런타임에서는 `/version`과 응답 body의 `version` 필드로, 빌드 시에는 이미지 태그로 쓴다. `release_version`이 다른 이미지 둘을 나란히 띄우면 그대로 **카나리 배포 실습**이 된다.

워크플로우는 재사용 워크플로우(`_dev-build.yml`, `_prod-release.yml`)를 서비스별 caller가 호출하는 구조이고, OIDC로 AWS role을 assume해 ECR에 푸시한다(액세스 키 미사용).

| 구분 | dev | prod |
|---|---|---|
| 태그 | `latest` + ref명 | `VERSION` 기반 SemVer (`v1.4.2`) |
| Image Updater 전략 | digest 감지 | semver |
| ECR 태그 불변성 | MUTABLE | IMMUTABLE |

세부 정책은 [docs/versioning-policy.md](docs/versioning-policy.md), AWS 계정 분리(workload / monitoring) 구조는 [docs/infrastructure.md](docs/infrastructure.md) 참고.

## 로컬 실행

```bash
docker compose up --build

curl http://localhost:8000/api/v1/products
curl -X POST http://localhost:8000/api/v1/orders \
  -H "Content-Type: application/json" \
  -d '{"product_id": "prod-001", "quantity": 1}'
```

OTLP Collector가 없어도 앱은 정상 동작한다(트레이스만 전송되지 않음).

## 기술 스택

Python 3.12 · FastAPI · httpx · structlog · OpenTelemetry · Prometheus · boto3 · Docker · GitHub Actions · Amazon ECR / EKS
