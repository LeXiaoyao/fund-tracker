# 基金持仓追踪
[打开看板](https://lexiaoyao.github.io/fund-tracker/)

配置中心增删后提交至 main 的 config/managers.json。使用仅授权本仓库 Contents 读写的细粒度令牌，页面只存草稿和仓库地址。也可复制 JSON 后到 GitHub 编辑。配置和持仓公开，切勿填入私密信息。

Mac 登录会话每周一、周四 09:00 同步。GitHub Actions 仅供手动运行。静态站点来自 main 的 docs。Python 3.11 安装 requirements.txt 后运行 `python scripts/fetch_and_build.py --mode all`。

auto 表示滚动两年和各基金任职期内最新相邻两季。重仓为各期前 N，变动按披露明细比较，含未变和待比对，A/C 份额按代码分别列出。季度披露范围不同，新进披露不能证明首次买入。公募按期末任职筛选，可能共同管理。私募为特特股公开股东记录与历史快照合并，非完整组合，日期可为非季末。无披露不推断清仓。私募经理与产品对应关系由名单维护。
