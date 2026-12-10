# 币安带单交易员公开操作监控

仅读取币安公开网页的组合详情与操作记录。不交易、不自动跟单、不需要币安 API Key，也不依赖第三方行情或 Cloudflare。

| 交易员 | 公开组合 ID |
| --- | --- |
| 熬鹰资本 | 5075281354358777856 |
| Btc星辰 | 4751838302089254401 |
| 鎏渊 | 5108371059752839168 |

名单以 `traders.json` 为准，其他原有组合留在文件中但停用。组合 ID 使用字符串；不同组合即使同名，也不合并状态。

## 启动、测试和暂停

1. 在 GitHub **Actions → Monitor public operation records → Run workflow** 选择默认分支。默认采集并发布公开 JSON，不写 Telegram 状态、不发送通知。定时触发目标为每 5 分钟，避开整点，未授权通知时同样只读。Fork 需要启用 Actions 和该工作流。GitHub 定时任务可能延迟或跳过，不是实时服务。参见 [GitHub 的 schedule 文档](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)。
2. 需要通知时，在 **Settings → Secrets and variables → Actions → Secrets** 自行添加 `TELEGRAM_BOT_TOKEN` 和 `TELEGRAM_CHAT_ID`。不要把凭据或私有聊天 ID 写进代码或日志。先手动运行工作流并选中 `test_notification`，确认收到标有“测试通知 · 不是真实交易”的消息。
3. 验证收件后，在同页 **Variables** 新建 `MONITOR_NOTIFICATIONS_ENABLED`，设为 `true`，才允许定时任务送真实通知。删掉该变量或设为 `false` 会恢复只读运行；如要连只读抓取也暂停，在 Actions 中禁用该工作流。修改开关不会撤销已经执行的任务。

本地只读检查（无需凭据）和回归测试：

    PYTHONPATH=src python -m yingcapital_monitor --check-api
    PYTHONPATH=src python -m unittest discover -s tests -v

## 公开 HTTP GET（供 ChatGPT 或脚本读取）

[trades.json](https://mzxsuperman.github.io/yingcapital-position-monitor/trades.json) 不需认证。每轮采集后由 GitHub Pages 发布，Telegram 开关不影响快照。目标间隔五分钟；判断新鲜度请看 `updated_at`，不要把 GitHub 缓存或工作流停顿当成无新交易。

- 每位交易员有 `latest`、按时间倒序的 `history_7d`、最近采集状态、完成时间和数据更新时间。窗口是采集开始时往前滚动 7×24 小时。
- 正常无记录返回空数组；采集失败返回 `null`，不会伪装成没交易。有不可解析记录时标记 `partial` 或 `error`。快照只代表当前这轮，不把过期记录伪装成本轮结果。时间以 `orderUpdateTime` 优先，缺失才回退至 `orderTime`，原始缺失值仍为 `null`。
- 只发布公开组合 ID、配置昵称和明确筛选的交易字段；不会发布账户信息、盈亏、通知凭据、原始 API 响应或监控状态分支。

## 字段、分页和失败恢复

- 监控使用公开网页内部的 `order-history`，不是币安开发者承诺长期稳定的 API。`position-history` 是仓位历史，可能包含部分平仓，不是完整订单流，也不是当前持仓；不作为信号源。
- 时间优先取原始毫秒字段 `orderUpdateTime`，缺失时回退到下单字段 `orderTime`。通知同时列出上海时间、UTC、原始时间戳、首次抓取时间及当时数据年龄；年龄不等于平台披露延迟。只按公开的 BUY/SELL 与 LONG/SHORT 描述买卖方向和增减仓可能性，不推断首次开仓或完全平仓。
- 每次覆盖最近 7 天。同一查询最多取 100 行；如返回总数更大，使用有重叠的时间分段，核对去重后的总数和首段样本，分段预算用完或核验不通过时不推进该组合状态。网页接口未提供可依赖的稳定订单 ID；用同一条操作的组合字段指纹去重，不以时间游标过滤晚到行。公开窗口之外、交付间隔超过窗口、或币安更改接口时，无法保证找回全部事件。
- 通知开关第一次成功运行只建基准，不补发历史。运行前恢复 `monitor-state`，先正常推送基准和待发事件，再发送，最后保存发送确认；分支已变化或无法写入时停止，绝不强推。如果 Telegram 明确失败，下次重试；如果 Telegram 已收件但 runner 在保存确认前中断，可能重复（至少一次语义）。状态仅存公开操作字段与去重信息，不存凭据；指纹会随使用时间增长，勿直接清空正在用的状态分支。
- 频率受平台限制：忙碌、限流、HTTP 或响应格式错误会明确报失败，不视为“无交易”。不要改用代理或地域绕过访问控制。

项目无 Python 三方运行时依赖；上游在项目元数据声明 MIT，仓库没有独立 LICENSE 文件。
