# 数据校验规则引擎

接收各数据源提交的校验任务，按规则集分配可过期的校验租约，核对校验报告与异常记录。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

## 离线规则包与断网试跑

质控中心把规则集导出为可实际运行的规则包文件（含签发编号、规则顺序、适用字段、实际阈值、校验类型和内容摘要），断网车间下载后直接核算，不必照单重填阈值。每次导出登记一条签发台账（`issuance`），分厂的试跑申请与回执写入收件台账（`trialrun`）。

```sh
# 源厂：导出规则包（下载文件），并查看签发台账
curl -OJ "http://127.0.0.1:8000/api/offline/rule-package?ruleset_id=4"
curl http://127.0.0.1:8000/api/offline/issuances

# 分厂：试跑入口——选择规则包文件和待验数据，实际核算一次，生成独立回执
curl -X POST http://127.0.0.1:8000/api/offline/trial-run -H 'Content-Type: application/json' \
  -d '{"package": <规则包文件内容>, "data": [{"测量值": 5}]}'

# 介质被拔后续办：用原申请号接着办，同名文件更换只认可核实的原签发件
curl -X POST http://127.0.0.1:8000/api/offline/trial-run/S4/continue -H 'Content-Type: application/json' \
  -d '{"package": <呈交的规则包文件内容>}'

# 回执已保存但值班员尚未收到答案时，仅凭原申请找回原回执
curl http://127.0.0.1:8000/api/offline/trial-run/S4/receipt

# 档案员补领原签发件
curl -OJ "http://127.0.0.1:8000/api/offline/issuances/<签发编号>/package"
```

规则包缺阈值等缺项时直接指出缺哪条规则的哪一项，本地同名规则不能补进去。续办时同名文件与受理登记的签发件不符：留存原件仍可核实就按原阈值继续运行；原件无从核实则保留原申请、停在等待原件并指出缺的是哪份签发件，用不到原版文件时数据行不能被判作通过。正式登记中的同名规则仍按正式阈值判断，试跑不占用新的申请号。
