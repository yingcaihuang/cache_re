# Anthropic Prompt Cache 基准测试工具

一个用于测试 [Anthropic Prompt Caching](https://docs.anthropic.com/en/docs/build-with-claude/prompt-caching) 功能的 Python 基准测试脚本。支持对比不同 TTL（5 分钟 / 1 小时）的缓存创建与读取效果，自动计算每次请求的详细计费明细，并生成可视化 HTML 报表。

---

## 功能特性

- **多 TTL 对比测试**：自动对比 `5m`（默认 ephemeral）和 `1h` 两种 TTL 策略的缓存行为
- **流式请求（Streaming）**：使用 SSE 流式接口，实时打印模型输出
- **详细计费明细**：按照平台实际计费口径（输入/补全/缓存读取/缓存创建），逐项计算并展示公式与金额
- **完整请求/响应记录**：每次请求的 Headers、Body、SSE 事件流均被完整记录
- **Key 自动脱敏**：所有展示输出（控制台 + HTML 报表）中的 API Key 自动脱敏处理（保留前 4 后 4，中间 `****`）
- **可视化 HTML 报表**：自动生成高颜值报表文件 `cache_report.html`，包含：
  - 缓存命中率 Badge
  - Token 用量对比表格
  - 分项计费明细卡片
  - 可折叠的请求/响应详情（Headers、Body、模型输出、原始 SSE 事件流）
- **成本可控**：缓存写入体积经过精简（5m: ~1200 tokens, 1h: ~2000 tokens），最大限度降低基准测试开销

---

## 项目结构

```
cache_re/
├── .env                # 环境变量配置（API Key、Base URL）
├── .gitignore          # Git 忽略规则（.env、venv、__pycache__）
├── cache.py            # 主测试脚本
├── cache_report_20260519_143052.html   # 运行后自动生成的 HTML 报表（带时间戳）
└── venv/               # Python 虚拟环境
```

---

## 快速开始

### 1. 环境要求

- Python 3.10+
- macOS / Linux / Windows

### 2. 克隆项目

```bash
git clone <your-repo-url>
cd cache_re
```

### 3. 创建虚拟环境并安装依赖

```bash
python3 -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install requests python-dotenv
```

### 4. 配置环境变量

编辑 `.env` 文件，填入你的 API 信息：

```env
API_BASE_URL=https://portal.dongzhou.cloud/v1/messages
API_KEY=你的API_KEY
```

> **安全提示**：`.env` 文件已被 `.gitignore` 忽略，不会被提交到版本库。

### 5. 运行测试

```bash
python cache.py
```

运行后会：
1. 依次测试 5m 和 1h 两种 TTL 的缓存
2. 每种 TTL 发送 2 次相同请求（间隔 3 秒），验证第二次是否命中缓存
3. 在控制台实时打印流式输出、Token 用量、计费明细
4. 在当前目录生成带时间戳的报表文件，如 `cache_report_20260519_143052.html`

### 6. 查看报表

```bash
open cache_report_*.html          # macOS
xdg-open cache_report_*.html     # Linux
```

> 每次运行都会生成新文件（不会覆盖历史报表），方便对比不同时间的测试结果。

---

## 计费规则

脚本内置的计费价格（可在 `cache.py` 顶部修改）：

| 计费项 | 价格 |
|--------|------|
| 输入（Input） | $5.00 / 1M tokens |
| 补全（Output） | $25.00 / 1M tokens |
| 缓存读取（Cache Read） | $0.50 / 1M tokens |
| 5m 缓存创建（Cache Write） | $6.25 / 1M tokens |
| 1h 缓存创建（Cache Write） | $10.00 / 1M tokens |

### 计费公式

每次请求的费用 = 提示 tokens × 输入价格 + 缓存读取 tokens × 缓存读取价格 + 缓存创建 tokens × 缓存创建价格 + 补全 tokens × 补全价格

示例输出：
```
提示 36 tokens / 1M tokens * $5.000000 +
Cache 1287 tokens / 1M tokens * $0.500000 +
5m缓存创建 0 tokens / 1M tokens * $6.250000 +
补全 27 tokens / 1M tokens * $25.000000 = $0.001504
```

---

## 缓存测试逻辑

### 测试流程

```
┌──────────────────────────────────────┐
│  对每个 TTL (5m, 1h) 执行：          │
│                                      │
│  1. 第 1 次请求 ── 预期触发缓存创建  │
│     ↓ 等待 3 秒                      │
│  2. 第 2 次请求 ── 预期命中缓存读取  │
│                                      │
│  对比 cache_creation vs cache_read   │
│  判定缓存是否生效                    │
└──────────────────────────────────────┘
```

### 缓存策略差异

| TTL | `cache_control` 写法 | 缓存文本重复次数 | 预期 tokens |
|-----|---------------------|-----------------|------------|
| 5m | `{"type": "ephemeral"}` （不传 ttl） | 60 次 | ~1200 |
| 1h | `{"type": "ephemeral", "ttl": "1h"}` | 100 次 | ~2000 |

> **为什么 5m 不传 `ttl` 字段？**
> 经测试发现，显式传 `"ttl": "5m"` 会导致缓存只创建不读取。不传 `ttl` 时，`ephemeral` 类型默认使用 5 分钟 TTL，缓存行为正常。

---

## 控制台输出示例

```
================ 开始测试 5m 缓存 ================

========== 5m 缓存：第 1 次请求 ==========
[请求] POST https://portal.dongzhou.cloud/v1/messages
[请求 Headers] {"Content-Type": "application/json", "x-api-key": "sk-6****0cIT", ...}
[请求 Body]
{ ... }

[响应] HTTP 200
好的，这是第一次请求的回复。

[流式完成] 共收到 18 个事件
input_tokens: 36
output_tokens: 27
cache_creation_input_tokens: 1287
cache_read_input_tokens: 0

日志详情  输入价格 $5.000000 / 1M tokens，补全价格 $25.000000 / 1M tokens，...
计费过程
输入价格：$5.000000 / 1M tokens
补全价格：$25.000000 / 1M tokens
缓存读取价格：$0.500000 / 1M tokens
5m缓存创建价格：$6.250000 / 1M tokens
提示 36 tokens / 1M tokens * $5.000000 + ... = $0.008924
仅供参考，以实际扣费为准
```

---

## HTML 报表说明

生成的 `cache_report_<timestamp>.html` 包含以下区域：

### 1. 顶部 Header
- 报表标题
- 整体运行时间范围（开始 ~ 结束）及耗时

### 2. TTL 测试卡片（每个 TTL 一张）
- **命中率 Badge**：绿色表示第二次请求命中缓存，黄色表示未命中
- **测试时间戳**：该用例的开始时间和结束时间（方便与第三方平台日志核对）
- **Token 对比表格**：列出每次请求的 HTTP 状态码、Input/Output tokens、Cache Write/Read tokens、费用
- **总费用汇总**：该 TTL 下两次请求的总费用
- **计费明细卡片**：每次请求的分项计费公式与金额

### 3. 可折叠详情块（每次请求一个）
点击「请求/响应详情（点击展开）」可查看：
- **请求 Headers**：含脱敏后的 API Key
- **请求 Body**：JSON 格式，system text 超长部分自动截断
- **模型输出**：完整的模型回复文本
- **原始 SSE 事件流**：流式返回的所有事件（超过 50 条自动省略中间部分）

---

## 配置参数

以下参数均在 `cache.py` 文件顶部，可根据需要调整：

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `MODEL` | `claude-opus-4-7` | 测试使用的模型 |
| `INPUT_PRICE_PER_1M` | `5.0` | 输入 token 价格（$/1M） |
| `OUTPUT_PRICE_PER_1M` | `25.0` | 补全 token 价格（$/1M） |
| `CACHE_READ_PRICE_PER_1M` | `0.5` | 缓存读取价格（$/1M） |
| `CACHE_CREATE_PRICE_PER_1M["5m"]` | `6.25` | 5m 缓存创建价格（$/1M） |
| `CACHE_CREATE_PRICE_PER_1M["1h"]` | `10.0` | 1h 缓存创建价格（$/1M） |

缓存写入体积控制（在 `send_request` 函数中）：

| TTL | 重复次数 | 预估 tokens | 说明 |
|-----|---------|------------|------|
| 5m | 60 | ~1200 | 刚超过最低 1024 门槛 |
| 1h | 100 | ~2000 | 体积更大，便于区分 |

---

## 脱敏规则

脚本会自动对以下模式进行脱敏处理：

- 以 `sk-` 或 `key_` 开头，后跟 8+ 个字母数字字符的字符串
- 连续 32+ 个字母数字字符的长字符串

处理方式：保留前 4 位和后 4 位，中间替换为 `****`。

示例：
```
原始：sk-6IDouwKXf4BVKJHzeZ7DawpYkPUtr7k82DGckQqKAl6h0cIT
脱敏：sk-6****0cIT
```

---

## 常见问题

### Q: 缓存始终不命中（两次请求都是 cache_creation）？

可能原因：
1. **beta header 问题**：对 `claude-opus-4-7` 等新模型，prompt caching 已是 GA 功能，不需要 `anthropic-beta` header。本脚本已移除该 header
2. **代理平台限制**：部分代理平台可能不完整支持缓存功能，需确认平台文档
3. **文本内容变化**：确保两次请求的 system 内容完全一致（脚本已保证）

### Q: 如何修改测试的模型？

编辑 `cache.py` 顶部的 `MODEL` 变量：
```python
MODEL = "claude-sonnet-4-20250514"  # 改为你需要的模型
```

### Q: 如何只测试单个 TTL？

修改 `main()` 函数，注释掉不需要的测试：
```python
def main():
    results = []
    results.append(test_cache_ttl("5m"))
    # time.sleep(5)
    # results.append(test_cache_ttl("1h"))
    generate_html_report(results)
```

### Q: 如何增加测试轮次？

修改 `test_cache_ttl()` 函数，增加更多 `send_request` 调用即可。

---

## License

MIT
