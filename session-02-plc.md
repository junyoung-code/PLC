# 세션 2 — PLC 통신

시작할 때 [progress.md](progress.md)의 공통 원칙과 현재 상태를 읽는다.

## 할 일

- [x] IP·포트·타임아웃을 설정으로 분리하고 Python의 TCP 통신으로 XGT 단일 비트·워드 읽기·쓰기를 구현한다.
- [x] 응답 길이·요청 대응·PLC 오류를 검사하고, TCP 응답이 나뉘어 도착하는 경우를 처리한다.
- [x] 가짜 PLC 서버로 정상 읽기·쓰기, 오류 응답, 통신 끊김·타임아웃을 검증한다.
- [ ] 마킹기 Windows PC에서 PLC 연결과 지정 주소 읽기를 확인한다.
- [ ] 쓰기는 승인된 테스트 주소에만 수행하고 재조회로 확인한다.

## 실행 방법

프로젝트 폴더에서 `python3 -B -m unittest discover -s tests -v`를 실행한다. 테스트가 `127.0.0.1`의 임시 포트에 가짜 PLC 서버를 띄우고 종료 시 정리한다.

통합 코드에서는 `PlcConfig.from_json(Path("plc-config.json"))`으로 접속 설정을 읽고 `with XgtClient(config) as client:` 안에서 `client.read(address)`와 `client.write(address, value)`를 순서대로 호출한다. 응답을 받지 못했을 때는 쓰기가 반영됐을 수 있으므로 클라이언트는 자동 재전송하지 않는다.

## 완료 기준

모의 테스트가 통과하고 실제 읽기·승인된 쓰기가 검증되어 있다. 주소나 장비가 없으면 실제 검증은 미완료로 남긴다.

종료할 때 실행 방법, 검증한 주소와 결과, 다음 작업을 [progress.md](progress.md)에 갱신한다.
