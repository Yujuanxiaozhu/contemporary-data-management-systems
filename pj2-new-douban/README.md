# 新豆瓣 · 电影评分与兴趣社区

[课程项目首页](../README.md) · [数据使用与导入](docs/DATA.md) · [数据库设计](docs/DATABASE.md) · [ER 图](docs/relations.svg) · [测试用例](docs/TESTS.md) · [AI 使用记录](docs/AI.md)

本项目是当代数据管理系统大作业二。使用 FastAPI、原生 JavaScript 和 PostgreSQL 实现影片检索、评分、短评、观看标记、片单、点赞、关注与动态。每部影片的来源参考分和站内五星评分独立保存。初次导入后站内榜单为空，用户投票后才有排名。

**数据范围**　仓库提供源码、建表脚本和测试说明。清洗后的课堂 JSON、许可记录和页面截图单独保存在本地。仅克隆仓库可以检查代码和建表脚本。运行完整演示需要使用获准的课堂数据目录，或按[采集说明](docs/DATA.md)准备自己的获准样本。

## 快速运行

在 Windows PowerShell 中从课程仓库根目录进入本项目。大作业一和大作业二各用独立的 Python 环境。已验证 Python 3.11.9 和 PostgreSQL 14.24，早期版本使用 PostgreSQL 17.12。

```powershell
Set-Location .\pj2-new-douban
python -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements.txt
$env:PJ2_PG_BIN = "C:\Program Files\PostgreSQL\14\bin"
$data = "..\..\课堂数据\正式样例"
& $py classroom.py validate $data
& $py classroom.py serve $data --reviewed-permission
```

请按本机安装位置调整 PJ2_PG_BIN，目录应包含 initdb、pg_ctl、createdb、psql 和 postgres。若这些程序都在 PATH 中，可省略该环境变量。将 $data 指向 Git 工作树以外、含 snapshot.json 与 permission.receipt 的获准目录。确认该批次的使用范围后再运行带 --reviewed-permission 的命令。

[demo.py](demo.py) 在回环地址初始化独立临时 PostgreSQL 实例，创建 pj2_new，执行 [schema.sql](schema.sql)，再用 [douban_seed.py](douban_seed.py) 在事务内导入快照。打开终端打印的本机地址即可。按 Ctrl+C 正常结束会清理本次数据库，快照文件保持不变。再次启动需要重新注册演示账号。

## 演示顺序

1. 按片名和标签筛选，点片名进入独立详情页。点击“← 返回列表”或浏览器后退可恢复筛选和浏览位置。
2. 注册测试账号，点片名后点击星星直接保存评分，再点其他星级即可改分，点击“撤销评分”清除本人的票。短评可独立发表，点星或撤销时保留输入框里的草稿。返回列表打开高分榜，点片名修改分数或撤票，再返回查看排名变化。
3. 从“我的记录”创建片单，加入两部作品并填写推荐语。
4. 在独立浏览器会话注册第二个账号，对第一个账号的短评点赞，再关注该用户并查看动态。

## 验证

```powershell
& $py verify_real.py $data --reviewed-permission
& $py verify_real_api.py $data --reviewed-permission
& $py verify_design.py $data --reviewed-permission --stdout-only
& $py verify_interactions.py $data --reviewed-permission
& $py -m pip install -r requirements-browser.txt
& $py verify_ui.py $data --reviewed-permission
```

[测试记录](docs/TESTS.md)包含七类共 41 条用例、执行步骤和实测日志索引。原课堂快照有 10 部影片、20 条来源短评，互动脚本的 42 组断言全部通过。复跑双片排名与片单至少需要两部影片。完整截图流程还依赖原课堂样例的特定筛选结果，详见[数据说明](docs/DATA.md)。

## 阅读代码

| 入口 | 内容 |
|---|---|
| [schema.sql](schema.sql) · [数据库设计](docs/DATABASE.md) | 14 张表、3 张视图、约束、触发器和索引 |
| [app.py](app.py) · [index.html](index.html) | 账户、影片、榜单、片单与社区接口及前端 |
| [collect_browser.py](collect_browser.py) · [collect_classroom.py](collect_classroom.py) | Edge 公开详情采集与早期 HTTP 方案 |
| [douban_seed.py](douban_seed.py) · [merge_classroom.py](merge_classroom.py) | 格式校验、去重导入、历史批次核验与合并 |
| [课堂入口](classroom.py) · [测试运行器](run_acceptance.py) | 数据隔离、演示与回归测试 |
| [测试日志节选](evidence/acceptance.txt) · [数据库核验](evidence/design.json) | 实测状态码、统计变化、约束及计划节点 |
