# Codbeing × Human30 에이전트 환경 시뮬레이션

이 문서는 Human30 코호트와 Codbeing 환경 엔진을 연결하는 실험 표면을 설명한다. Human30은 `body`, `memory`, `identity`, `korea` 네 층의 기록으로 30명 코호트를 만든다. 환경 엔진은 각 인물의 예산, 긴급성, 신뢰 기억, 위험 감수도, 공정성 민감도를 판단 상태로 계산하고 같은 인물을 시장이나 팀 규칙 안에 배치한다.

환경 실행은 제안, 반대 제안, 거절, 정착, 숨은 결함 충격, 구전 신호를 기록한다. `sim_seed`, 코호트 시드, 규칙이 같으면 같은 JSON 결과가 나온다. 여러 tick을 실행하면 앞 tick에서 발생한 결함과 부정적 구전 신호가 다음 tick의 판단에 전달된다.

## 반사실 실험

벤치마크 명령은 동일한 30명 코호트를 baseline과 intervention 두 arm에 넣는다. 두 arm의 코호트, 판단 상태, 사회 그래프는 같아야 한다. intervention에서 바꿀 수 있는 규칙 키를 실험 선언에 적고, 엔진이 반환한 `diff.rule_delta`가 그 집합과 정확히 일치하는지 검사한다. persona flip의 `why` 값도 선언된 규칙 원인에 포함되어야 한다.

`benchmarks/counterfactual_benchmark.py`에는 다음 세 가지 실험이 있다.

1. **Perishable Village Market Pricing/Trust**는 수수료, 보증 집행, 숨은 결함률을 바꿔 가격 압력과 품질 신뢰의 변화를 본다.
2. **AI Product Pricing & Privacy Consent Proposal**은 기본 가격과 수수료를 조정하고 인증 품질 신호를 켜서, 가격 제안과 명시적 품질·동의 신호가 persona별 정착에 미치는 차이를 본다.
3. **Team Governance Rule Change**는 협상 가능 라운드, 반대 제안 폭, 긴급 할인 규칙을 바꿔 팀의 공통 운영 규칙이 합의에 미치는 영향을 본다.

각 실험은 기본 2 라운드와 1 tick으로 실행하며 실험별 실행 시간이 0.95초 이상이면 실패한다. 이 시간 기준은 모델 호출이나 외부 서비스 지연을 측정하는 기준이 아니라, 현재 로컬 표준 라이브러리 엔진의 회귀 감시 기준이다.

실험 결과는 stdout에 JSON으로 출력된다. 파일로 보관하려면 다음처럼 실행한다.

```bash
python -m benchmarks.counterfactual_benchmark --cohort-seed 1 --json-out /tmp/human30-counterfactual.json
```

이 실험은 생성된 persona가 실제 사람의 행동이나 선호를 예측한다고 주장하지 않는다. `why`와 실패 원인은 모델 내부의 명시적 규칙과 관찰값에 근거한 감사용 라벨이다. 개인정보 동의나 팀 거버넌스의 실제 법적·조직적 효력을 판정하지 않는다.

## Web Studio 스모크 테스트

Web Studio는 Python 표준 라이브러리의 `ThreadingHTTPServer`로 실행한다. 통합 테스트는 운영 진입점과 같은 `StudioRequestHandler`를 0번 포트로 띄워 운영체제가 정한 ephemeral port를 사용한다. 테스트는 HTML과 `/index.html`, 코호트·캐릭터 조회, 코호트 생성, 장면 실행, 다중 실행, 심문, 단일축 반사실, 환경 단일 실행과 비교 실행, 프롬프트 API를 HTTP로 호출한다.

페이지 안의 inline JavaScript는 테스트 임시 파일로 추출해 `node --check`로 문법을 검사한다. HTML에 `console.error`가 남아 있는지도 검사한다. 테스트 종료 시 서버를 종료하고 테스트가 만든 임시 코호트 파일을 삭제한다.

## 로컬과 CI 실행

```bash
uv run --with pytest pytest -q
python -m benchmarks.counterfactual_benchmark --max-seconds 0.95
node --test tests/card_renderer.test.cjs
```

GitHub Actions는 Python 3.11과 3.12에서 pytest와 벤치마크를 실행하고, Web Studio JavaScript 문법 검사를 위해 Node.js 22를 설치한다. 벤치마크는 외부 API 키 없이 내장 엔진만 사용한다.

환경 엔진의 결과는 시드와 규칙에 대해 결정적이지만, 실행 시간은 CPU와 CI 부하에 따라 달라질 수 있다. 따라서 JSON의 실행 시간은 성능 회귀를 확인하는 관찰값이며 실험 결과의 인과 효과 크기를 뜻하지 않는다.
