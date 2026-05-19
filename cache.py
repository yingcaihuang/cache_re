import os
import json
import re
import time
import html as html_mod
from datetime import datetime
import requests
from dotenv import load_dotenv

load_dotenv()

API_URL = os.getenv("API_BASE_URL", "https://portal.dongzhou.cloud/v1/messages")
API_KEY = os.getenv("API_KEY", "")

MODEL = "claude-opus-4-7"

INPUT_PRICE_PER_1M = 5.0
OUTPUT_PRICE_PER_1M = 25.0
CACHE_READ_PRICE_PER_1M = 0.5
CACHE_CREATE_PRICE_PER_1M = {
    "5m": 6.25,
    "1h": 10.0,
}

# 缓存创建后等待生效的延迟秒数（代理平台可能有传播延迟）
CACHE_READY_DELAY = 8


def mask_sensitive(text: str) -> str:
    """对字符串中的 key/token 做脱敏处理：保留前4后4，中间用 * 替代"""
    def _mask(m):
        val = m.group(0)
        if len(val) <= 12:
            return val[:3] + "****" + val[-3:]
        return val[:4] + "****" + val[-4:]
    return re.sub(r'(?:sk-|key_)[A-Za-z0-9_\-]{8,}|[A-Za-z0-9_\-]{32,}', _mask, text)


def sanitize_for_display(obj) -> str:
    """将对象序列化为 JSON 字符串并脱敏"""
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    return mask_sensitive(text)


def calculate_billing(cache_ttl: str, usage: dict):
    input_tokens = usage.get("input_tokens") or 0
    output_tokens = usage.get("output_tokens") or 0
    cache_read_tokens = usage.get("cache_read_input_tokens") or 0

    # 按 API 返回的 cache_creation 明细分别计价
    cache_creation_detail = usage.get("cache_creation") or {}
    cache_5m_tokens = cache_creation_detail.get("ephemeral_5m_input_tokens") or 0
    cache_1h_tokens = cache_creation_detail.get("ephemeral_1h_input_tokens") or 0

    # 如果没有明细字段，回退到总量并使用当前 TTL 的价格
    cache_create_total = usage.get("cache_creation_input_tokens") or 0
    if cache_5m_tokens == 0 and cache_1h_tokens == 0 and cache_create_total > 0:
        if cache_ttl == "1h":
            cache_1h_tokens = cache_create_total
        else:
            cache_5m_tokens = cache_create_total

    input_cost = input_tokens / 1_000_000 * INPUT_PRICE_PER_1M
    output_cost = output_tokens / 1_000_000 * OUTPUT_PRICE_PER_1M
    cache_read_cost = cache_read_tokens / 1_000_000 * CACHE_READ_PRICE_PER_1M
    cache_5m_cost = cache_5m_tokens / 1_000_000 * CACHE_CREATE_PRICE_PER_1M["5m"]
    cache_1h_cost = cache_1h_tokens / 1_000_000 * CACHE_CREATE_PRICE_PER_1M["1h"]
    cache_create_cost = cache_5m_cost + cache_1h_cost
    total_cost = input_cost + output_cost + cache_read_cost + cache_create_cost

    # 构建 summary 和 detail_lines
    summary_parts = [
        f"输入价格 ${INPUT_PRICE_PER_1M:.6f} / 1M tokens",
        f"补全价格 ${OUTPUT_PRICE_PER_1M:.6f} / 1M tokens",
        f"缓存读取价格 ${CACHE_READ_PRICE_PER_1M:.6f} / 1M tokens",
    ]
    detail_lines = [
        f"输入价格：${INPUT_PRICE_PER_1M:.6f} / 1M tokens",
        f"补全价格：${OUTPUT_PRICE_PER_1M:.6f} / 1M tokens",
        f"缓存读取价格：${CACHE_READ_PRICE_PER_1M:.6f} / 1M tokens",
    ]
    if cache_5m_tokens > 0:
        summary_parts.append(f"5m缓存创建价格 ${CACHE_CREATE_PRICE_PER_1M['5m']:.6f} / 1M tokens")
        detail_lines.append(f"5m缓存创建价格：${CACHE_CREATE_PRICE_PER_1M['5m']:.6f} / 1M tokens")
    if cache_1h_tokens > 0:
        summary_parts.append(f"1h缓存创建价格 ${CACHE_CREATE_PRICE_PER_1M['1h']:.6f} / 1M tokens")
        detail_lines.append(f"1h缓存创建价格：${CACHE_CREATE_PRICE_PER_1M['1h']:.6f} / 1M tokens")
    if cache_5m_tokens == 0 and cache_1h_tokens == 0:
        summary_parts.append(f"缓存创建 0 tokens")
    summary = "，".join(summary_parts)

    # 构建公式
    formula_parts = [
        f"提示 {input_tokens} tokens / 1M tokens * ${INPUT_PRICE_PER_1M:.6f}",
        f"Cache {cache_read_tokens} tokens / 1M tokens * ${CACHE_READ_PRICE_PER_1M:.6f}",
    ]
    if cache_5m_tokens > 0:
        formula_parts.append(f"5m缓存创建 {cache_5m_tokens} tokens / 1M tokens * ${CACHE_CREATE_PRICE_PER_1M['5m']:.6f}")
    if cache_1h_tokens > 0:
        formula_parts.append(f"1h缓存创建 {cache_1h_tokens} tokens / 1M tokens * ${CACHE_CREATE_PRICE_PER_1M['1h']:.6f}")
    formula_parts.append(f"补全 {output_tokens} tokens / 1M tokens * ${OUTPUT_PRICE_PER_1M:.6f}")
    formula = " + ".join(formula_parts)

    return {
        "summary": summary,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_5m_tokens": cache_5m_tokens,
        "cache_1h_tokens": cache_1h_tokens,
        "cache_create_total": cache_5m_tokens + cache_1h_tokens,
        "input_cost": input_cost,
        "output_cost": output_cost,
        "cache_read_cost": cache_read_cost,
        "cache_5m_cost": cache_5m_cost,
        "cache_1h_cost": cache_1h_cost,
        "cache_create_cost": cache_create_cost,
        "formula": formula,
        "total_cost": total_cost,
        "detail_lines": detail_lines,
    }


def send_request(cache_ttl: str, request_round: int):
    headers = {
        "Content-Type": "application/json",
        "x-api-key": API_KEY,
        "anthropic-version": "2023-06-01",
    }

    repeat_count = 60 if cache_ttl == "5m" else 100
    cached_text = (
        f"这是用于测试 {cache_ttl} prompt cache 的固定长文本。\n"
        f"该段用于区分不同 TTL 的缓存写入体积，{cache_ttl} 使用重复次数 {repeat_count}。\n"
        "下面内容需要保持完全一致，才能测试缓存创建和读取。\n\n"
        + ("缓存测试内容。请保持这一段内容不变。\n" * repeat_count)
    )

    cache_control = {"type": "ephemeral"}
    if cache_ttl == "1h":
        cache_control["ttl"] = "1h"

    payload = {
        "model": MODEL,
        "max_tokens": 200,
        "stream": True,
        "system": [
            {
                "type": "text",
                "text": cached_text,
                "cache_control": cache_control
            }
        ],
        "messages": [
            {
                "role": "user",
                "content": f"这是 {cache_ttl} 缓存测试的第 {request_round} 次请求，请简单回复。"
            }
        ]
    }

    # 打印请求信息（脱敏）
    display_headers = {k: (mask_sensitive(v) if "key" in k.lower() else v) for k, v in headers.items()}
    print(f"\n========== {cache_ttl} 缓存：第 {request_round} 次请求 ==========")
    print(f"[请求] POST {API_URL}")
    print(f"[请求 Headers] {json.dumps(display_headers, ensure_ascii=False)}")
    # payload 太长时截断 system text
    display_payload = json.loads(json.dumps(payload))
    if display_payload.get("system"):
        for block in display_payload["system"]:
            if block.get("text") and len(block["text"]) > 200:
                block["text"] = block["text"][:100] + f"...(省略，共{len(block['text'])}字符)..." + block["text"][-50:]
    print(f"[请求 Body]\n{json.dumps(display_payload, ensure_ascii=False, indent=2)}")

    # 流式请求
    response = requests.post(
        API_URL,
        headers=headers,
        json=payload,
        timeout=120,
        stream=True,
    )

    print(f"\n[响应] HTTP {response.status_code}")

    if response.status_code != 200:
        body = response.text
        print(f"[响应 Body] {body}")
        return None

    # 解析 SSE 流
    usage = {}
    content_parts = []
    raw_events = []

    for line in response.iter_lines(decode_unicode=True):
        if not line:
            continue
        raw_events.append(line)

        if not line.startswith("data: "):
            continue
        data_str = line[len("data: "):]
        if data_str.strip() == "[DONE]":
            break

        try:
            event = json.loads(data_str)
        except json.JSONDecodeError:
            continue

        event_type = event.get("type", "")

        if event_type == "message_start":
            msg = event.get("message", {})
            usage = msg.get("usage", {})
        elif event_type == "content_block_delta":
            delta = event.get("delta", {})
            if delta.get("type") == "text_delta":
                text_piece = delta.get("text", "")
                content_parts.append(text_piece)
                print(text_piece, end="", flush=True)
        elif event_type == "message_delta":
            delta_usage = event.get("usage", {})
            usage.update(delta_usage)

    print()  # 换行

    # 组装最终数据
    data = {
        "usage": usage,
        "content": "".join(content_parts),
        "_http_status": response.status_code,
        "_request_round": request_round,
        "_request_payload": payload,
        "_request_headers": headers,
        "_raw_events": raw_events,
    }

    print(f"\n[流式完成] 共收到 {len(raw_events)} 个事件")
    print("input_tokens:", usage.get("input_tokens"))
    print("output_tokens:", usage.get("output_tokens"))
    print("cache_creation_input_tokens:", usage.get("cache_creation_input_tokens"))
    print("cache_read_input_tokens:", usage.get("cache_read_input_tokens"))

    billing = calculate_billing(cache_ttl, usage)
    data["_billing"] = billing

    print("\n日志详情 ", billing["summary"])
    print("计费过程")
    for line in billing["detail_lines"]:
        print(line)
    print(f"{billing['formula']} = ${billing['total_cost']:.6f}")
    print("仅供参考，以实际扣费为准")

    return data


def test_cache_ttl(cache_ttl: str):
    print(f"\n\n================ 开始测试 {cache_ttl} 缓存 ================")
    test_start_time = datetime.now()
    print(f"[开始时间] {test_start_time.strftime('%Y-%m-%d %H:%M:%S')}")

    first = send_request(cache_ttl, 1)

    print(f"\n[等待缓存生效] {CACHE_READY_DELAY}s ...")
    time.sleep(CACHE_READY_DELAY)

    second = send_request(cache_ttl, 2)

    test_end_time = datetime.now()

    print(f"\n================ {cache_ttl} 缓存测试结果 ================")

    first_usage = first.get("usage", {}) if first else {}
    second_usage = second.get("usage", {}) if second else {}

    first_creation = first_usage.get("cache_creation_input_tokens") or 0
    first_read = first_usage.get("cache_read_input_tokens") or 0

    second_creation = second_usage.get("cache_creation_input_tokens") or 0
    second_read = second_usage.get("cache_read_input_tokens") or 0

    print("第一次请求：")
    print(f"  缓存创建 tokens: {first_creation}")
    print(f"  缓存读取 tokens: {first_read}")

    print("第二次请求：")
    print(f"  缓存创建 tokens: {second_creation}")
    print(f"  缓存读取 tokens: {second_read}")

    if first_creation > 0 and second_read > 0:
        conclusion = f"{cache_ttl} 缓存创建和读取测试成功"
    elif first_creation > 0 and second_creation > 0:
        conclusion = f"{cache_ttl} 第一次创建成功，但第二次未命中缓存"
    elif second_read > 0:
        conclusion = f"{cache_ttl} 读取到了已有缓存"
    else:
        conclusion = f"{cache_ttl} 未观察到明显的缓存创建或读取"

    second_request_hit_rate = 100 if second_read > 0 else 0
    print(f"结论：{conclusion}")
    print(f"命中率摘要：第二次请求命中率 {second_request_hit_rate}%")
    print(f"[结束时间] {test_end_time.strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"[耗时] {(test_end_time - test_start_time).total_seconds():.1f}s")

    return {
        "ttl": cache_ttl,
        "start_time": test_start_time.strftime("%Y-%m-%d %H:%M:%S"),
        "end_time": test_end_time.strftime("%Y-%m-%d %H:%M:%S"),
        "first": {
            "http_status": (first or {}).get("_http_status"),
            "input_tokens": first_usage.get("input_tokens") or 0,
            "output_tokens": first_usage.get("output_tokens") or 0,
            "cache_creation_input_tokens": first_creation,
            "cache_read_input_tokens": first_read,
            "billing": (first or {}).get("_billing"),
            "request_payload": (first or {}).get("_request_payload"),
            "request_headers": (first or {}).get("_request_headers"),
            "raw_events": (first or {}).get("_raw_events"),
            "content": (first or {}).get("content", ""),
        },
        "second": {
            "http_status": (second or {}).get("_http_status"),
            "input_tokens": second_usage.get("input_tokens") or 0,
            "output_tokens": second_usage.get("output_tokens") or 0,
            "cache_creation_input_tokens": second_creation,
            "cache_read_input_tokens": second_read,
            "billing": (second or {}).get("_billing"),
            "request_payload": (second or {}).get("_request_payload"),
            "request_headers": (second or {}).get("_request_headers"),
            "raw_events": (second or {}).get("_raw_events"),
            "content": (second or {}).get("content", ""),
        },
        "conclusion": conclusion,
        "second_request_hit_rate": second_request_hit_rate,
    }


def generate_html_report(results, output_path="cache_report.html", run_start=None, run_end=None):
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    run_start_str = run_start.strftime("%Y-%m-%d %H:%M:%S") if run_start else "-"
    run_end_str = run_end.strftime("%Y-%m-%d %H:%M:%S") if run_end else "-"
    run_duration = f"{(run_end - run_start).total_seconds():.1f}s" if run_start and run_end else "-"

    cards = []
    for item in results:
        ttl = html_mod.escape(item["ttl"])
        conclusion = html_mod.escape(item["conclusion"])
        hit_rate = item["second_request_hit_rate"]

        first = item["first"]
        second = item["second"]
        badge_class = "ok" if hit_rate > 0 else "warn"

        first_billing = first.get("billing")
        second_billing = second.get("billing")

        def billing_html_block(title, billing):
            if not billing:
                return f'<div class="billing-block"><h3>{title}</h3><p>无计费数据</p></div>'
            detail_html = "<br>".join(html_mod.escape(line) for line in billing["detail_lines"])
            formula_html = html_mod.escape(billing["formula"])
            summary_html = html_mod.escape(billing["summary"])
            return (
                f'<div class="billing-block">'
                f'<h3>{title}</h3>'
                f'<p class="billing-summary">{summary_html}</p>'
                f'<p class="billing-process">{detail_html}</p>'
                f'<p class="billing-formula">{formula_html} = <strong>${billing["total_cost"]:.6f}</strong></p>'
                f'<p class="billing-note">仅供参考，以实际扣费为准</p>'
                f'</div>'
            )

        def request_response_block(title, req_data):
            if not req_data.get("request_payload"):
                return ""
            safe_headers = sanitize_for_display(req_data.get("request_headers") or {})
            payload_copy = json.loads(json.dumps(req_data.get("request_payload") or {}))
            if payload_copy.get("system"):
                for block in payload_copy["system"]:
                    if block.get("text") and len(block["text"]) > 200:
                        block["text"] = block["text"][:100] + f'...(省略，共{len(block["text"])}字符)...' + block["text"][-50:]
            safe_payload = sanitize_for_display(payload_copy)
            raw = req_data.get("raw_events") or []
            if len(raw) > 50:
                shown_events = raw[:30] + [f"... 省略 {len(raw) - 40} 条 ..."] + raw[-10:]
            else:
                shown_events = raw
            safe_events = html_mod.escape("\n".join(shown_events))
            content_text = html_mod.escape(req_data.get("content", ""))
            return f'''
            <details class="req-resp-details">
                <summary>{title}</summary>
                <div class="detail-content">
                    <h4>请求 Headers</h4>
                    <pre>{html_mod.escape(safe_headers)}</pre>
                    <h4>请求 Body</h4>
                    <pre>{html_mod.escape(safe_payload)}</pre>
                    <h4>模型输出</h4>
                    <pre>{content_text}</pre>
                    <h4>原始 SSE 事件流</h4>
                    <pre class="sse-events">{safe_events}</pre>
                </div>
            </details>
            '''

        first_cost = first_billing["total_cost"] if first_billing else 0
        second_cost = second_billing["total_cost"] if second_billing else 0
        ttl_total_cost = first_cost + second_cost

        card = f'''
        <section class="card">
            <div class="card-head">
                <h2>{ttl} 缓存测试</h2>
                <span class="badge {badge_class}">第二次命中率 {hit_rate}%</span>
            </div>
            <p class="test-time">开始：{item.get('start_time', '-')} ｜ 结束：{item.get('end_time', '-')}</p>
            <p class="conclusion">{conclusion}</p>
            <table>
                <thead>
                    <tr>
                        <th>请求轮次</th>
                        <th>HTTP</th>
                        <th>Input</th>
                        <th>Output</th>
                        <th>Cache Write</th>
                        <th>Cache Read</th>
                        <th>Cost</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>第 1 次</td>
                        <td>{first['http_status'] if first['http_status'] is not None else '-'}</td>
                        <td>{first['input_tokens']}</td>
                        <td>{first['output_tokens']}</td>
                        <td>{first['cache_creation_input_tokens']}</td>
                        <td>{first['cache_read_input_tokens']}</td>
                        <td>${first_cost:.6f}</td>
                    </tr>
                    <tr>
                        <td>第 2 次</td>
                        <td>{second['http_status'] if second['http_status'] is not None else '-'}</td>
                        <td>{second['input_tokens']}</td>
                        <td>{second['output_tokens']}</td>
                        <td>{second['cache_creation_input_tokens']}</td>
                        <td>{second['cache_read_input_tokens']}</td>
                        <td>${second_cost:.6f}</td>
                    </tr>
                </tbody>
            </table>
            <p class="ttl-total">本 TTL 两次请求总费用：<strong>${ttl_total_cost:.6f}</strong></p>
            <div class="billing-grid">
                {billing_html_block('第 1 次请求计费明细', first_billing)}
                {billing_html_block('第 2 次请求计费明细', second_billing)}
            </div>
            {request_response_block('第 1 次请求/响应详情（点击展开）', first)}
            {request_response_block('第 2 次请求/响应详情（点击展开）', second)}
        </section>
        '''
        cards.append(card)

    html_content = f'''<!doctype html>
<html lang="zh-CN">
<head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>Prompt Cache 测试报表</title>
    <style>
        :root {{
            --bg: #f4f7fb;
            --ink: #162433;
            --sub: #4f6478;
            --card: #ffffff;
            --line: #dde6f0;
            --ok: #0f766e;
            --ok-bg: #ccfbf1;
            --warn: #a16207;
            --warn-bg: #fef3c7;
            --shadow: 0 10px 30px rgba(21, 34, 50, 0.12);
        }}
        * {{ box-sizing: border-box; }}
        body {{
            margin: 0;
            font-family: "Poppins", "Noto Sans SC", "PingFang SC", sans-serif;
            background: radial-gradient(circle at 10% 10%, #dbeafe 0, transparent 35%),
                        radial-gradient(circle at 90% 20%, #cffafe 0, transparent 30%),
                        var(--bg);
            color: var(--ink);
        }}
        .wrap {{
            max-width: 1060px;
            margin: 44px auto;
            padding: 0 18px;
        }}
        header {{
            background: linear-gradient(120deg, #0ea5e9, #22c55e);
            color: #fff;
            border-radius: 18px;
            padding: 24px 26px;
            box-shadow: var(--shadow);
            margin-bottom: 22px;
        }}
        h1 {{
            margin: 0;
            font-size: 30px;
            letter-spacing: 0.4px;
        }}
        .meta {{
            margin-top: 8px;
            opacity: 0.92;
            font-size: 14px;
        }}
        .grid {{
            display: grid;
            gap: 18px;
        }}
        .card {{
            background: var(--card);
            border: 1px solid var(--line);
            border-radius: 16px;
            box-shadow: var(--shadow);
            padding: 18px;
        }}
        .card-head {{
            display: flex;
            justify-content: space-between;
            gap: 10px;
            align-items: center;
            flex-wrap: wrap;
        }}
        .card h2 {{
            margin: 0;
            font-size: 22px;
        }}
        .badge {{
            padding: 6px 10px;
            border-radius: 999px;
            font-weight: 600;
            font-size: 13px;
            border: 1px solid transparent;
        }}
        .badge.ok {{
            color: var(--ok);
            background: var(--ok-bg);
            border-color: #99f6e4;
        }}
        .badge.warn {{
            color: var(--warn);
            background: var(--warn-bg);
            border-color: #fde68a;
        }}
        .test-time {{
            color: #475569;
            font-size: 13px;
            margin: 6px 0 4px;
            font-family: "SF Mono", "Fira Code", monospace;
        }}
        .conclusion {{
            color: var(--sub);
            margin: 10px 0 14px;
        }}
        table {{
            width: 100%;
            border-collapse: collapse;
            overflow: hidden;
            border-radius: 10px;
            border: 1px solid var(--line);
            background: #fbfdff;
        }}
        th, td {{
            text-align: left;
            padding: 10px 12px;
            border-bottom: 1px solid var(--line);
            font-size: 14px;
        }}
        th {{
            color: #113455;
            background: #eef6ff;
            font-weight: 600;
        }}
        tr:last-child td {{ border-bottom: none; }}
        .ttl-total {{
            margin: 12px 0;
            color: #0f172a;
            font-weight: 600;
        }}
        .billing-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
            gap: 12px;
        }}
        .billing-block {{
            border: 1px solid var(--line);
            background: #f8fbff;
            border-radius: 12px;
            padding: 12px;
        }}
        .billing-block h3 {{
            margin: 0 0 8px;
            font-size: 16px;
        }}
        .billing-summary, .billing-process, .billing-formula, .billing-note {{
            margin: 6px 0;
            font-size: 13px;
            line-height: 1.6;
        }}
        .billing-note {{
            color: #64748b;
        }}
        details.req-resp-details {{
            margin-top: 12px;
            border: 1px solid var(--line);
            border-radius: 10px;
            overflow: hidden;
        }}
        details.req-resp-details summary {{
            padding: 10px 14px;
            background: #f0f6ff;
            cursor: pointer;
            font-weight: 600;
            font-size: 14px;
            color: #1e40af;
            user-select: none;
        }}
        details.req-resp-details summary:hover {{
            background: #dbeafe;
        }}
        .detail-content {{
            padding: 12px 14px;
            background: #fcfdff;
        }}
        .detail-content h4 {{
            margin: 14px 0 6px;
            font-size: 13px;
            color: #334155;
        }}
        .detail-content h4:first-child {{
            margin-top: 0;
        }}
        .detail-content pre {{
            background: #1e293b;
            color: #e2e8f0;
            padding: 12px;
            border-radius: 8px;
            font-size: 12px;
            line-height: 1.5;
            overflow-x: auto;
            white-space: pre-wrap;
            word-break: break-all;
            max-height: 400px;
            overflow-y: auto;
        }}
        .detail-content pre.sse-events {{
            max-height: 300px;
            font-size: 11px;
        }}
        @media (max-width: 720px) {{
            h1 {{ font-size: 24px; }}
            .card h2 {{ font-size: 19px; }}
            th, td {{ font-size: 13px; padding: 8px 9px; }}
        }}
    </style>
</head>
<body>
    <div class="wrap">
        <header>
            <h1>Prompt Cache 测试报表</h1>
            <div class="meta">运行时间：{run_start_str} ~ {run_end_str}（耗时 {run_duration}）</div>
        </header>
        <main class="grid">{''.join(cards)}</main>
    </div>
</body>
</html>
'''

    with open(output_path, "w", encoding="utf-8") as fp:
        fp.write(html_content)

    print(f"\nHTML 报表已生成：{output_path}")


def main():
    if not API_KEY:
        raise RuntimeError("请在 .env 文件中设置 API_KEY")

    run_start = datetime.now()
    results = []

    results.append(test_cache_ttl("5m"))
    time.sleep(5)
    results.append(test_cache_ttl("1h"))

    run_end = datetime.now()
    timestamp = run_start.strftime("%Y%m%d_%H%M%S")
    output_path = f"cache_report_{timestamp}.html"
    generate_html_report(results, output_path=output_path, run_start=run_start, run_end=run_end)


if __name__ == "__main__":
    main()
