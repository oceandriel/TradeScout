"""Core TradeScout B2B customer search Agent orchestrator."""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import urlparse

from tradescout.agent.crawler import CrawledPage, extract_emails, fetch_company_page
from tradescout.database import Database
from tradescout.llm import LLMClient, LLMError
from tradescout.search import (
    SearchProviderError,
    SearchProviderRegistry,
    SearchRequest,
    SearchResult,
    extract_domain,
)

logger = logging.getLogger(__name__)

# Large social/marketplace/encyclopedia domains that are usually directories rather than direct company sites
AGGREGATOR_DOMAINS = frozenset(
    {
        "linkedin.com",
        "facebook.com",
        "instagram.com",
        "twitter.com",
        "x.com",
        "youtube.com",
        "tiktok.com",
        "wikipedia.org",
        "reddit.com",
        "pinterest.com",
        "amazon.com",
        "ebay.com",
        "alibaba.com",
        "aliexpress.com",
        "made-in-china.com",
        "globalsources.com",
        "kompass.com",
        "europages.com",
        "thomasnet.com",
        "dnb.com",
        "zoominfo.com",
        "crunchbase.com",
    }
)


def _is_aggregator_domain(domain: str) -> bool:
    d = (domain or "").lower()
    return any(d == agg or d.endswith(f".{agg}") for agg in AGGREGATOR_DOMAINS)


def _root_website(url: str) -> str:
    try:
        parsed = urlparse(url)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
    except Exception:
        pass
    return url


def _clean_company_name(title: str, domain: str) -> str:
    if not title:
        return domain
    # Split common title separators like "Company Name - Leading Supplier" or "Home | Company"
    parts = re.split(r"\s+[|\-–—:]\s+", title.strip())
    best = parts[0].strip()
    generic = {"home", "welcome", "official website", "contact", "contact us", "about", "about us"}
    if best.lower() in generic and len(parts) > 1:
        best = parts[1].strip()
    return best[:100] if best else domain


class TradeScoutAgent:
    """Coordinates query planning, Serper search, website crawling, and lead synthesis."""

    def __init__(self, db: Database, registry: SearchProviderRegistry) -> None:
        self.db = db
        self.registry = registry

    def start_task_async(
        self,
        *,
        industry: str,
        country: str,
        keywords: str = "",
        max_queries: int | None = None,
        crawl_websites: bool | None = None,
    ) -> dict[str, Any]:
        """Create a task record and launch execution in a background thread."""
        settings = self.db.get_settings(mask_secrets=False)
        provider_id = str(settings.get("search_provider") or "serper")
        llm_enabled = bool(settings.get("llm_enabled", True))
        llm_model = str(settings.get("llm_model") or "") if llm_enabled else "rule-based"

        task = self.db.create_task(
            industry=industry.strip(),
            country=country.strip(),
            keywords=keywords.strip(),
            search_provider=provider_id,
            llm_model=llm_model,
        )

        worker = threading.Thread(
            target=self.run_task,
            kwargs={
                "task_id": task["id"],
                "max_queries": max_queries,
                "crawl_websites": crawl_websites,
            },
            daemon=True,
            name=f"tradescout-task-{task['id']}",
        )
        worker.start()
        return task

    def run_task(
        self,
        *,
        task_id: str,
        max_queries: int | None = None,
        crawl_websites: bool | None = None,
    ) -> dict[str, Any]:
        """Execute a B2B lead discovery task end-to-end."""
        task = self.db.get_task(task_id)
        if not task:
            raise ValueError(f"Task {task_id} not found")

        settings = self.db.get_settings(mask_secrets=False)
        industry = task["industry"]
        country = task["country"]
        keywords = task["keywords"]

        q_limit = max(1, min(int(max_queries or settings.get("max_queries_per_task", 3)), 6))
        should_crawl = (
            bool(settings.get("crawl_websites", True))
            if crawl_websites is None
            else bool(crawl_websites)
        )
        crawl_timeout = max(3, min(int(settings.get("crawl_timeout_seconds", 8)), 20))
        max_sites = max(1, min(int(settings.get("max_sites_to_crawl", 12)), 25))
        per_query = max(3, min(int(settings.get("search_results_per_query", 10)), 100))
        language = str(settings.get("serper_default_hl") or "en")
        cache_enabled = bool(settings.get("search_cache_enabled", True))
        try:
            cache_ttl_hours = max(1, min(int(settings.get("search_cache_ttl_hours", 168)), 720))
        except (TypeError, ValueError):
            cache_ttl_hours = 168

        provider_id = str(settings.get("search_provider") or "serper")
        llm_enabled = bool(settings.get("llm_enabled", True))
        llm_client = LLMClient.from_settings(settings)
        use_llm = llm_enabled and llm_client.is_configured()

        try:
            # 1. Initialize search provider
            self.db.update_task(
                task_id,
                status="running",
                progress=10,
                current_step="正在规划 B2B 搜索策略...",
                append_log=f"任务启动：目标行业「{industry}」，目标国家「{country}」，搜索引擎「{provider_id}」。",
            )
            search_provider = self.registry.create(provider_id, settings)

            # 2. Plan search queries
            if use_llm:
                try:
                    queries = self._plan_queries_with_llm(llm_client, industry, country, keywords, q_limit)
                    self.db.update_task(
                        task_id,
                        progress=25,
                        queries=queries,
                        append_log=f"LLM ({llm_client.model}) 生成了 {len(queries)} 条搜索指令。",
                    )
                except LLMError as exc:
                    queries = self._plan_queries_fallback(industry, country, keywords, q_limit)
                    self.db.update_task(
                        task_id,
                        progress=25,
                        queries=queries,
                        append_log=f"LLM 规划失败（{exc}），已切换为内置 B2B 模板检索。",
                    )
                    use_llm = False
            else:
                queries = self._plan_queries_fallback(industry, country, keywords, q_limit)
                self.db.update_task(
                    task_id,
                    progress=25,
                    queries=queries,
                    append_log=(
                        "未启用或未配置 LLM，使用内置 B2B 规则模式执行检索与抽取。"
                        if not llm_client.is_configured()
                        else "已选择规则模式，使用内置 B2B 模板执行检索。"
                    ),
                )

            # 3. Execute searches
            queries = self._dedupe_queries(queries)[:q_limit]
            self.db.update_task(
                task_id,
                progress=35,
                current_step=f"正在通过 {search_provider.display_name} 检索潜在客户...",
            )

            all_results: list[SearchResult] = []
            seen_urls: set[str] = set()
            cache_hits = 0
            api_calls = 0
            executed = 0
            for idx, q in enumerate(queries, start=1):
                executed = idx
                cache_key = self._search_cache_key(provider_id, q, country, language, per_query)
                results: list[SearchResult] | None = None
                if cache_enabled:
                    cached_payload = self.db.get_cached_search(cache_key, cache_ttl_hours)
                    if cached_payload is not None:
                        parsed_results = [
                            item
                            for item in (self._search_result_from_dict(entry) for entry in cached_payload)
                            if item is not None
                        ]
                        if parsed_results or not cached_payload:
                            results = parsed_results
                            cache_hits += 1
                            self.db.update_task(
                                task_id,
                                append_log=f"执行搜索 ({idx}/{len(queries)}): {q}（命中本地缓存，未消耗 API）",
                            )

                if results is None:
                    self.db.update_task(
                        task_id,
                        append_log=f"执行搜索 ({idx}/{len(queries)}): {q}",
                    )
                    results = search_provider.search(
                        SearchRequest(
                            query=q,
                            country=country,
                            language=language,
                            num_results=per_query,
                        )
                    )
                    api_calls += 1
                    if cache_enabled:
                        self.db.save_cached_search(
                            cache_key=cache_key,
                            provider=provider_id,
                            query=q,
                            country=country,
                            language=language,
                            num_results=per_query,
                            results=[self._search_result_to_dict(item) for item in results],
                        )

                for res in results:
                    if res.url not in seen_urls:
                        seen_urls.add(res.url)
                        all_results.append(res)

                # 已达到待分析域名上限时，继续搜索的结果也会被丢弃，提前结束以节省 API 次数
                if idx < len(queries):
                    direct_domains = {
                        res.domain or extract_domain(res.url)
                        for res in all_results
                        if not _is_aggregator_domain(res.domain or extract_domain(res.url))
                    }
                    if len(direct_domains) >= max_sites:
                        self.db.update_task(
                            task_id,
                            append_log=(
                                f"已获得 {len(direct_domains)} 个独立企业域名，达到分析上限，"
                                f"跳过剩余 {len(queries) - idx} 条搜索（节省 API 调用）。"
                            ),
                        )
                        break

            if cache_enabled:
                self.db.clear_expired_search_cache(max(24, cache_ttl_hours * 2))
            self.db.update_task(
                task_id,
                append_log=(
                    f"搜索汇总：计划 {len(queries)} 条，实际执行 {executed} 条，缓存命中 {cache_hits} 条，"
                    f"调用 {search_provider.display_name} API {api_calls} 次。"
                ),
            )

            # Prioritize direct company websites over aggregator directories, deduplicate by domain
            candidates = self._select_candidates(all_results, max_sites=max_sites)
            self.db.update_task(
                task_id,
                progress=55,
                current_step=f"共获取 {len(all_results)} 条搜索结果，筛选出 {len(candidates)} 个候选企业域名。",
                append_log=f"去重后保留 {len(candidates)} 个独立候选域名准备分析。",
            )

            if not candidates:
                self.db.update_task(
                    task_id,
                    status="completed",
                    progress=100,
                    current_step="搜索完成，未发现匹配的候选网站。",
                    leads_count=0,
                    append_log="未检索到符合条件的网站结果，建议调整行业词或关键词重试。",
                    finished=True,
                )
                return self.db.get_task(task_id) or {}

            # 4. Crawl candidate websites for emails & company details
            crawled_map: dict[str, CrawledPage] = {}
            if should_crawl:
                self.db.update_task(
                    task_id,
                    progress=65,
                    current_step=f"正在抓取 {len(candidates)} 个候选官网的联系方式与企业信息...",
                )
                crawled_map = self._crawl_candidates(candidates, timeout=crawl_timeout)
                email_hits = sum(1 for c in crawled_map.values() if c.emails)
                self.db.update_task(
                    task_id,
                    progress=80,
                    append_log=f"官网抓取完成：成功访问 {sum(1 for c in crawled_map.values() if c.fetch_ok)}/{len(candidates)} 个站点，发现邮箱 {email_hits} 家。",
                )

            # 5. Extract structured B2B leads
            self.db.update_task(
                task_id,
                progress=85,
                current_step="正在整理结构化客户档案并写入数据库...",
            )

            extracted_leads = self._extract_leads(
                candidates=candidates,
                crawled_map=crawled_map,
                industry=industry,
                country=country,
                provider_name=search_provider.display_name,
                llm_client=llm_client if use_llm else None,
                task_id=task_id,
            )

            saved_count = 0
            new_count = 0
            for lead_data in extracted_leads:
                _, created = self.db.upsert_lead(lead_data)
                saved_count += 1
                if created:
                    new_count += 1

            self.db.update_task(
                task_id,
                status="completed",
                progress=100,
                current_step=f"任务完成！共整理 {saved_count} 家潜在客户（新增 {new_count} 家）。",
                leads_count=saved_count,
                append_log=f"入库完成：共保存/更新 {saved_count} 条客户资料，其中新增 {new_count} 条。",
                finished=True,
            )
        except (SearchProviderError, Exception) as exc:
            logger.exception("Task %s failed", task_id)
            self.db.update_task(
                task_id,
                status="failed",
                current_step="任务执行失败",
                error_message=str(exc),
                append_log=f"任务异常终止：{exc}",
                finished=True,
            )

        return self.db.get_task(task_id) or {}

    # ------------------------------------------------------------------
    # Query planning
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Search cache helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_query(query: str) -> str:
        return " ".join(str(query).split()).strip().lower()

    @classmethod
    def _dedupe_queries(cls, queries: list[str]) -> list[str]:
        """Drop duplicate queries (case/whitespace-insensitive) while keeping order."""
        seen: set[str] = set()
        unique: list[str] = []
        for query in queries:
            text = str(query).strip()
            key = cls._normalize_query(text)
            if not key or key in seen:
                continue
            seen.add(key)
            unique.append(text)
        return unique

    @classmethod
    def _search_cache_key(
        cls,
        provider: str,
        query: str,
        country: str,
        language: str,
        num_results: int,
    ) -> str:
        raw = "|".join(
            (
                provider.strip().lower(),
                cls._normalize_query(query),
                country.strip().lower(),
                language.strip().lower(),
                str(int(num_results)),
            )
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _search_result_to_dict(result: SearchResult) -> dict[str, Any]:
        return {
            "title": result.title,
            "url": result.url,
            "snippet": result.snippet,
            "position": result.position,
            "provider": result.provider,
            "domain": result.domain,
        }

    @staticmethod
    def _search_result_from_dict(data: Any) -> SearchResult | None:
        if not isinstance(data, dict) or not data.get("url"):
            return None
        try:
            return SearchResult(
                title=str(data.get("title") or ""),
                url=str(data.get("url") or ""),
                snippet=str(data.get("snippet") or ""),
                position=int(data.get("position") or 0),
                provider=str(data.get("provider") or ""),
                domain=str(data.get("domain") or ""),
            )
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _plan_queries_fallback(industry: str, country: str, keywords: str, limit: int) -> list[str]:
        kw = f" {keywords}" if keywords else ""
        templates = [
            f'"{industry}" "{country}" distributor OR importer OR wholesaler{kw}',
            f'"{industry}" "{country}" supplier company contact email{kw}',
            f'{industry} {country} B2B buyer dealer importer{kw}',
            f'{industry} {country} "contact us" "@"{kw}',
            f'{industry} companies in {country}{kw}',
        ]
        return templates[:limit]

    @staticmethod
    def _plan_queries_with_llm(
        llm: LLMClient,
        industry: str,
        country: str,
        keywords: str,
        limit: int,
    ) -> list[str]:
        prompt = (
            "You are a senior B2B foreign trade lead-generation specialist.\n"
            f"Target Industry: {industry}\n"
            f"Target Country: {country}\n"
            f"Extra Keywords / Buyer Type: {keywords or 'importer, distributor, wholesaler, B2B buyer'}\n\n"
            f"Generate {limit} effective Google Search queries to find real B2B companies "
            "(importers, distributors, wholesalers, OEM buyers, or local industry players) "
            "in the target country and industry, prioritizing queries that surface official company websites "
            "and contact pages rather than social media or marketplaces.\n"
            "Do not use Google advanced search operators such as site:, inurl:, intitle: or filetype:, "
            "because the search API free plan rejects them.\n"
            "Do not explain your reasoning or use markdown code fences.\n"
            'Return ONLY a compact JSON object like: {"queries": ["query 1", "query 2"]}.'
        )
        data = llm.chat_json(
            [
                {"role": "system", "content": "Output valid JSON only, without markdown or explanations."},
                {"role": "user", "content": prompt},
            ],
            temperature=0.3,
            max_tokens=1500,
        )
        raw_queries = data.get("queries") if isinstance(data, dict) else data
        if not isinstance(raw_queries, list):
            raise LLMError("LLM 返回的 queries 格式不正确。")
        cleaned = [str(q).strip() for q in raw_queries if str(q).strip()]
        if not cleaned:
            raise LLMError("LLM 未生成有效搜索词。")
        return cleaned[:limit]

    # ------------------------------------------------------------------
    # Candidate selection & crawling
    # ------------------------------------------------------------------

    @staticmethod
    def _select_candidates(results: list[SearchResult], max_sites: int) -> list[SearchResult]:
        direct: list[SearchResult] = []
        aggregators: list[SearchResult] = []
        seen_domains: set[str] = set()

        for res in results:
            domain = res.domain or extract_domain(res.url)
            if not domain or domain in seen_domains:
                continue
            seen_domains.add(domain)
            if _is_aggregator_domain(domain):
                aggregators.append(res)
            else:
                direct.append(res)

        combined = direct if len(direct) >= max_sites else direct + aggregators
        return combined[:max_sites]

    @staticmethod
    def _crawl_candidates(candidates: list[SearchResult], timeout: int) -> dict[str, CrawledPage]:
        crawled: dict[str, CrawledPage] = {}
        workers = min(6, max(1, len(candidates)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_map = {
                pool.submit(fetch_company_page, cand.url, timeout): cand.url
                for cand in candidates
                if not _is_aggregator_domain(cand.domain)
            }
            for fut in as_completed(future_map):
                url = future_map[fut]
                try:
                    crawled[url] = fut.result()
                except Exception as exc:
                    crawled[url] = CrawledPage(url=url, domain=extract_domain(url), error=str(exc))
        return crawled

    # ------------------------------------------------------------------
    # Lead synthesis
    # ------------------------------------------------------------------

    def _extract_leads(
        self,
        *,
        candidates: list[SearchResult],
        crawled_map: dict[str, CrawledPage],
        industry: str,
        country: str,
        provider_name: str,
        llm_client: LLMClient | None,
        task_id: str,
    ) -> list[dict[str, Any]]:
        if not llm_client:
            return [
                self._build_rule_based_lead(
                    cand,
                    crawled_map.get(cand.url),
                    industry=industry,
                    country=country,
                    provider_name=provider_name,
                    task_id=task_id,
                )
                for cand in candidates
            ]

        all_leads: list[dict[str, Any]] = []
        batch_size = 5
        for i in range(0, len(candidates), batch_size):
            batch = candidates[i : i + batch_size]
            try:
                batch_leads = self._extract_batch_with_llm(
                    llm_client=llm_client,
                    batch=batch,
                    crawled_map=crawled_map,
                    industry=industry,
                    country=country,
                    provider_name=provider_name,
                    task_id=task_id,
                )
                all_leads.extend(batch_leads)
            except LLMError as exc:
                self.db.update_task(
                    task_id,
                    append_log=f"部分批次 LLM 解析失败（{exc}），已自动回退规则抽取。",
                )
                for cand in batch:
                    all_leads.append(
                        self._build_rule_based_lead(
                            cand,
                            crawled_map.get(cand.url),
                            industry=industry,
                            country=country,
                            provider_name=provider_name,
                            task_id=task_id,
                        )
                    )
        deduped: list[dict[str, Any]] = []
        seen_domains: set[str] = set()
        for lead in all_leads:
            domain = str(lead.get("domain") or "").strip().lower()
            if not domain or domain in seen_domains:
                continue
            seen_domains.add(domain)
            deduped.append(lead)
        return deduped

    @staticmethod
    def _extract_batch_with_llm(
        *,
        llm_client: LLMClient,
        batch: list[SearchResult],
        crawled_map: dict[str, CrawledPage],
        industry: str,
        country: str,
        provider_name: str,
        task_id: str,
    ) -> list[dict[str, Any]]:
        candidate_blocks: list[str] = []
        by_domain: dict[str, tuple[SearchResult, CrawledPage | None]] = {}

        for idx, cand in enumerate(batch, start=1):
            page = crawled_map.get(cand.url)
            by_domain[cand.domain] = (cand, page)
            snippet_emails = extract_emails(cand.snippet, preferred_domain=cand.domain)
            merged_emails = list(dict.fromkeys((page.emails if page else []) + snippet_emails))
            excerpt = page.text_excerpt[:1400] if page and page.text_excerpt else ""
            candidate_blocks.append(
                f"--- Candidate {idx} ---\n"
                f"URL: {cand.url}\n"
                f"Domain: {cand.domain}\n"
                f"Search Title: {cand.title}\n"
                f"Search Snippet: {cand.snippet}\n"
                f"Page Title: {page.title if page else ''}\n"
                f"Detected Emails: {', '.join(merged_emails[:5])}\n"
                f"Page Text Excerpt: {excerpt}"
            )

        user_prompt = (
            f"Target Industry: {industry}\n"
            f"Target Country: {country}\n\n"
            "Analyze the candidates below. Filter out pure news articles, Wikipedia, or irrelevant sites "
            "if they are clearly not a B2B company/buyer/supplier, and extract structured B2B leads.\n"
            "For each valid company, return:\n"
            "- company_name: Clean official company name\n"
            "- website: Company homepage URL (e.g. https://example.com)\n"
            "- domain: Domain name matching one of the candidates\n"
            "- country: Country name\n"
            "- industry: Specific B2B industry/business focus\n"
            "- contact_person: Named contact person & role if explicitly found, otherwise ''\n"
            "- email: Best business email if found, otherwise ''\n"
            "- source_url: Exact URL where this lead was discovered\n"
            "- notes: 1 concise Chinese sentence describing their business relevance\n\n"
            "Do not explain your reasoning or use markdown code fences.\n"
            'Return ONLY JSON: {"leads": [ ... ]}\n\n'
            + "\n\n".join(candidate_blocks)
        )

        data = llm_client.chat_json(
            [
                {
                    "role": "system",
                    "content": "You are a precise B2B data extraction agent. Output valid JSON only, without markdown or explanations.",
                },
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.1,
            max_tokens=3000,
        )
        raw_leads = data.get("leads") if isinstance(data, dict) else data
        if not isinstance(raw_leads, list):
            raise LLMError("LLM 返回的 leads 结构不是数组。")

        results: list[dict[str, Any]] = []
        for item in raw_leads:
            if not isinstance(item, dict):
                continue
            website = str(item.get("website") or item.get("source_url") or "").strip()
            domain = extract_domain(str(item.get("domain") or website))
            cand_pair = by_domain.get(domain)
            cand = cand_pair[0] if cand_pair else None
            page = cand_pair[1] if cand_pair else None

            if not website and cand:
                website = _root_website(cand.url)
            if not domain and website:
                domain = extract_domain(website)

            email = str(item.get("email") or "").strip().lower()
            if not email and page and page.emails:
                email = page.emails[0]
            elif not email and cand:
                snip_emails = extract_emails(cand.snippet, preferred_domain=domain)
                if snip_emails:
                    email = snip_emails[0]

            source_url = str(item.get("source_url") or (cand.url if cand else website)).strip()
            results.append(
                {
                    "task_id": task_id,
                    "company_name": str(item.get("company_name") or "").strip() or _clean_company_name(cand.title if cand else "", domain),
                    "website": _root_website(website) if website else "",
                    "domain": domain,
                    "country": str(item.get("country") or country).strip(),
                    "industry": str(item.get("industry") or industry).strip(),
                    "contact_person": str(item.get("contact_person") or "").strip(),
                    "email": email,
                    "source_url": source_url,
                    "source_provider": provider_name,
                    "notes": str(item.get("notes") or "").strip(),
                }
            )
        return results

    @staticmethod
    def _build_rule_based_lead(
        cand: SearchResult,
        page: CrawledPage | None,
        *,
        industry: str,
        country: str,
        provider_name: str,
        task_id: str,
    ) -> dict[str, Any]:
        domain = cand.domain or extract_domain(cand.url)
        snippet_emails = extract_emails(cand.snippet, preferred_domain=domain)
        emails = (page.emails if page else []) + snippet_emails
        best_email = emails[0] if emails else ""
        title_source = (page.title if page and page.title else cand.title)
        company_name = _clean_company_name(title_source, domain)
        note = cand.snippet[:180] if cand.snippet else (page.meta_description[:180] if page else "")
        source_url = page.contact_url if (page and page.contact_url and best_email) else cand.url

        return {
            "task_id": task_id,
            "company_name": company_name,
            "website": _root_website(cand.url),
            "domain": domain,
            "country": country,
            "industry": industry,
            "contact_person": "",
            "email": best_email,
            "source_url": source_url,
            "source_provider": provider_name,
            "notes": note,
        }
