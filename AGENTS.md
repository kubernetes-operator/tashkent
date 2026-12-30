# tashkent — 에이전트 규칙

공통 규칙은 `/ai/AGENTS.md`(= `/ai/CLAUDE.md`)를 따른다. 이 파일에는 이 프로젝트에만 해당하는 내용만 적는다.

- 소유/프로필: personal / legacy
- 목적: 구 3D Model Factory(3d-factory의 이전 세대)

## 불변조건
- 동결(legacy). 보안 조치 외 기능 변경 금지.
- 후속 개발은 `/ai/3d-factory`에서 한다.

## 작업 범위와 금지
- `3d-model-factory/`의 빈 `.agents/`, `.codex/` 디렉터리는 무시한다.

## 구조와 명령
- 검증: 없음
- 배포: 없음(기존 `3d-model-factory/k8s` 매니페스트는 참고용)
