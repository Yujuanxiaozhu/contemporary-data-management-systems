# 课堂数据与复现范围

仓库内保留采集、清洗、导入和验证代码。课程要求的清洗结果为本地 snapshot.json，保存于 Git 工作树之外。课堂快照、真实简介、短评正文、许可凭据、浏览器审计文件、截图和数据库备份均不随代码发布。原站评分与短评会变化，重新采集的结果不保证与历史快照相同。

## 使用已有课堂样例

数据目录需要与版本库分开。若目录结构如下，可直接使用 [README](../README.md) 中的相对路径。

```text
工作目录/
├─ contemporary-data-management-systems/
│  └─ pj2-new-douban/
└─ 课堂数据/
   └─ 正式样例/
      ├─ snapshot.json
      └─ permission.receipt
```

permission.receipt 是对应批次的使用范围记录。文件摘要只用于匹配输入，不能代替许可。不要把文件内容粘贴到 GitHub 问题、提交记录或公开说明中。

| 数据层次 | 字段与规则 |
|---|---|
| 批次 | format 为 pj2-snapshot-v1，source 为 douban，scope 为 course_only，permission_sha256 与本地凭据匹配，films 为列表 |
| 作品 | id、url、captured_at、title、year、directors、tags、synopsis、score、short_reviews |
| 节选 | excerpt 与所属影片的短评列表 url，不记录用户账号或头像 |
| 校验 | 编号与链接匹配，时间带时区，片名、署名、标签和简介非空，每片 1 至 3 条不同节选 |
| 更新 | 来源键冲突时保留站内编号，拒绝较旧来源覆盖，原子更新署名、分类和节选，不重置站内互动 |

## 采集独立批次

仅在已确认允许的范围内，用本机 Edge 访问正常可见的公开电影详情。为每个新批次创建仓库之外的新目录，放入与本次使用范围一致的 permission.receipt。使用 README 中的虚拟环境，输入实际获准的影片编号。

```powershell
& $py -m pip install -r requirements-browser.txt
$batch = "..\..\课堂数据\新批次"
$ids = (Read-Host "输入获准采集的影片编号，以空格分隔") -split "\s+"
& $py collect_browser.py $batch @ids --channel msedge --reviewed-permission
& $py classroom.py validate $batch
```

浏览器脚本先检查 robots.txt，再依次访问最多十个不同编号，不处理访问验证。遇到停止提示时先核对 browser-audit.json 与已接收条数。早期 HTTP 脚本曾返回 302，实际批量采集采用 Edge 路线。成功的独立批次可直接作为 $data 传入，无需调用绑定历史快照摘要的 merge_classroom.py。

## 复现边界

- 核对表结构不需要电影正文。可在空的独立测试库执行 schema.sql。完整演示由课堂入口自动初始化，请勿对已有业务库重复执行建表脚本。
- 一个样例可验证导入和回读，无法证明跨片排序正确。多片回归至少需要两部不同作品。
- verify_screens.py 用原课堂数据执行固定的正负筛选，要求“星＋科幻”命中一部且“星＋犯罪”为空。该脚本还依赖初始导入顺序，替换数据时需重新设计预期值。
- 公开测试记录用站内编号表示作品，采集和截图日志只保留节选。实际情况见[测试用例](TESTS.md)和[早期回归记录](REAL_DATA.md)。
