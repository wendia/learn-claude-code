#!/usr/bin/env python3
"""
ai_digest.py - 每日 AI 信息摘要

自动抓取 RSS + GitHub Releases，用 LLM 过滤总结。
输出 markdown 文件到 docs/digests/ 目录。

用法:
    python scripts/ai_digest.py              # 默认过去 24 小时
    python scripts/ai_digest.py --hours 48   # 过去 48 小时
    python scripts/ai_digest.py --hours 168  # 过去 1 周
"""

import argparse
import json
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import feedparser
from anthropic import Anthropic
from dotenv import load_dotenv

load_dotenv(override=True)

# ── 配置 ──────────────────────────────────────────────

# RSS 源（精选）
FEEDS = {
    "Anthropic Blog": "https://www.anthropic.com/rss.xml",
    "OpenAI Blog": "https://openai.com/blog/rss.xml",
    "HuggingFace Blog": "https://huggingface.co/blog/feed.xml",
    "Simon Willison": "https://simonwillison.net/atom/everything/",
}

# GitHub 仓库追踪
REPOS = [
    "anthropics/anthropic-sdk-python",
    "anthropics/claude-code",
    "ollama/ollama",
    "huggingface/transformers",
]

# LLM 总结 prompt
SUMMARY_PROMPT = """你是一个 AI agent 开发者的信息助手。

从以下信息中筛选和总结，只保留与以下主题相关的：
1. LLM 模型能力变化（新模型、benchmark、上下文长度）
2. Agent 框架/工具更新（SDK、MCP、Claude Code）
3. 蒸馏/微调/本地部署的新进展
4. 多模型编排/multi-agent 的新方法
5. Prompt engineering / tool_use 的新技巧

对每条相关信息：
- 用一句话总结"这是什么"
- 用一句话说"这对 agent 开发者意味着什么"
- 标注重要程度：⭐（了解即可）⭐⭐（值得关注）⭐⭐⭐（立刻行动）
- 附上链接

不相关的直接跳过。如果没有相关信息，说"本期无需关注的内容"。

用中文回答。"""

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "docs" / "digests"


# ── 数据抓取 ──────────────────────────────────────────

def fetch_rss(hours: int) -> list[dict]:
    """抓取 RSS 源中最近 N 小时的文章"""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    articles = []
    for source, url in FEEDS.items():
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:15]:
                published = None
                if hasattr(entry, "published_parsed") and entry.published_parsed:
                    published = datetime(
                        *entry.published_parsed[:6], tzinfo=timezone.utc
                    )
                elif hasattr(entry, "updated_parsed") and entry.updated_parsed:
                    published = datetime(
                        *entry.updated_parsed[:6], tzinfo=timezone.utc
                    )

                if published and published > cutoff:
                    articles.append({
                        "type": "article",
                        "source": source,
                        "title": entry.title,
                        "summary": getattr(entry, "summary", "")[:500],
                        "link": entry.link,
                        "date": published.strftime("%Y-%m-%d"),
                    })
        except Exception as e:
            print(f"  [RSS] {source} 抓取失败: {e}")
    return articles


def fetch_github_releases(hours: int) -> list[dict]:
    """抓取 GitHub 仓库的最近 releases"""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    releases = []
    for repo in REPOS:
        try:
            url = f"https://api.github.com/repos/{repo}/releases?per_page=5"
            req = urllib.request.Request(
                url, headers={"User-Agent": "ai-digest-bot"}
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read())
                for r in data:
                    pub = datetime.fromisoformat(
                        r["published_at"].replace("Z", "+00:00")
                    )
                    if pub > cutoff:
                        releases.append({
                            "type": "release",
                            "source": repo,
                            "title": f"{repo} {r['tag_name']}",
                            "summary": (r["body"] or "")[:500],
                            "link": r["html_url"],
                            "date": pub.strftime("%Y-%m-%d"),
                        })
        except Exception as e:
            print(f"  [GitHub] {repo} 抓取失败: {e}")
    return releases


# ── LLM 总结 ──────────────────────────────────────────

def summarize(items: list[dict], model: str = "claude-haiku-4-20250514") -> str:
    """用 LLM 过滤和总结"""
    if not items:
        return "本期无新内容。"

    items_text = "\n\n".join(
        f"[{it['type'].upper()}] [{it['source']}] {it['title']} ({it['date']})\n"
        f"{it['summary']}\n{it['link']}"
        for it in items
    )

    client = Anthropic()
    response = client.messages.create(
        model=model,
        max_tokens=2000,
        messages=[{
            "role": "user",
            "content": f"{SUMMARY_PROMPT}\n\n---\n\n以下是原始信息（共 {len(items)} 条）：\n\n{items_text}",
        }],
    )
    return response.content[0].text


# ── 输出 ──────────────────────────────────────────────

def save_digest(content: str, items: list[dict], hours: int) -> Path:
    """保存摘要为 markdown 文件"""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    today = date.today()
    filepath = OUTPUT_DIR / f"{today}.md"

    rss_count = sum(1 for it in items if it["type"] == "article")
    release_count = sum(1 for it in items if it["type"] == "release")

    md = f"""# AI Digest {today}

> 时间范围: 过去 {hours} 小时 | RSS 文章: {rss_count} | GitHub Releases: {release_count}

---

{content}

---

## 原始数据

| 来源 | 标题 | 日期 |
|------|------|------|
"""
    for it in items:
        md += f"| {it['source']} | [{it['title']}]({it['link']}) | {it['date']} |\n"

    filepath.write_text(md, encoding="utf-8")
    return filepath


# ── 主流程 ──────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="AI 每日信息摘要")
    parser.add_argument("--hours", type=int, default=24, help="抓取过去 N 小时 (默认 24)")
    args = parser.parse_args()

    print(f"📡 抓取过去 {args.hours} 小时的 AI 信息...\n")

    # 1. 抓取
    print("  [1/3] 抓取 RSS...")
    rss_items = fetch_rss(args.hours)
    print(f"        → {len(rss_items)} 篇文章")

    print("  [2/3] 抓取 GitHub Releases...")
    gh_items = fetch_github_releases(args.hours)
    print(f"        → {len(gh_items)} 个 release")

    all_items = rss_items + gh_items

    # 2. 总结
    print("  [3/3] LLM 总结...")
    summary = summarize(all_items)

    # 3. 保存
    filepath = save_digest(summary, all_items, args.hours)
    print(f"\n✅ 摘要已保存到: {filepath}")
    print(f"\n{'='*60}\n")
    print(summary)


if __name__ == "__main__":
    main()
