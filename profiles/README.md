# profiles/

本仓库不放任何项目或公司框架的配置。这个目录是查找链的最后一站，留空即可。

- 项目层配置（包名、探针、UI 规则）放项目仓库的 `Tools/device_qa/profiles/<项目>.json`。
- 框架层配置（多个项目共用的 SDK 时间源 / 埋点队列 / 事件总线等）放公司内部仓库或各项目仓库，经 `DEVICE_QA_PROFILES` 或项目目录自动发现加进来。
- 写法见 `examples/framework-template.json` 和 `examples/project-template.json`。
