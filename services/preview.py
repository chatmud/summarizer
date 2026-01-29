import json
import hashlib
import html2text
import httpx
import re
from datetime import datetime
from typing import Optional, Tuple, Union
from functools import lru_cache
from urllib.parse import urlparse
from redis.asyncio import Redis
from playwright.async_api import async_playwright, Page, Browser, BrowserContext
from openai import AsyncOpenAI
from bs4 import BeautifulSoup
from waybackpy import WaybackMachineSaveAPI
from config import Config
from models import LinkPreview, SummarizedLinkPreview
from extractors.metadata import MetadataExtractor
from utils.mime_handler import MimeHandler
from utils.logging import setup_logger

logger = setup_logger(__name__)

class PreviewService:
    def __init__(self):
        self.redis: Optional[Redis] = None
        self.aclient = AsyncOpenAI()
        self.browser: Optional[Browser] = None
        self.h2t = html2text.HTML2Text()
        self.h2t.ignore_links = True
        self.h2t.ignore_images = True
        self.h2t.ignore_emphasis = True
        self.h2t.body_width = 0
        self.playwright = None
        
    async def initialize(self):
        self.redis = await self._init_redis()
        self.playwright, self.browser = await self._init_browser()

    async def _init_redis(self) -> Optional[Redis]:
        try:
            redis = Redis.from_url(Config.get_redis_url(), decode_responses=True)
            await redis.ping()
            return redis
        except (ConnectionError, TimeoutError, OSError) as e:
            logger.error(f"Redis connection failed: {e}")
            return None

    def _is_youtube_url(self, url: str) -> bool:
        parsed = urlparse(url)
        domain = parsed.netloc.lower()
        return ('youtube.com' in domain or 'youtu.be' in domain) and ('watch?v=' in url or 'youtu.be/' in url)

    def _is_spotify_url(self, url: str) -> bool:
        parsed = urlparse(url)
        domain = parsed.netloc.lower()
        spotify_types = ['/track/', '/album/', '/playlist/', '/artist/', '/show/', '/episode/']
        return 'open.spotify.com' in domain and any(t in url for t in spotify_types)

    def _needs_javascript(self, url: str) -> bool:
        js_domains = [
            'vimeo.com', 'tiktok.com',
            'twitter.com', 'x.com', 'instagram.com', 'facebook.com',
            'linkedin.com', 'reddit.com', 'medium.com', 'substack.com'
        ]
        parsed = urlparse(url)
        domain = parsed.netloc.lower()
        return any(js_domain in domain for js_domain in js_domains)

    async def _get_youtube_preview(self, url: str) -> dict:
        try:
            oembed_url = f"https://www.youtube.com/oembed?url={url}&format=json"
            
            async with httpx.AsyncClient() as client:
                response = await client.get(oembed_url, timeout=10)
                response.raise_for_status()
                data = response.json()
            
            preview_data = {
                'status': 'success',
                'url': url,
                'title': data.get('title', ''),
                'description': f"Video by {data.get('author_name', 'Unknown')} on YouTube",
                'image': data.get('thumbnail_url'),
                'favicon': 'https://www.youtube.com/s/desktop/54e547bd/img/logos/favicon_144x144.png',
                'author': data.get('author_name'),
                'keywords': ['video', 'youtube'],
                'language': 'en',
                'metadata': {
                    'opengraph': {
                        'og:type': 'video',
                        'og:title': data.get('title'),
                        'og:description': f"Video by {data.get('author_name')}",
                        'og:image': data.get('thumbnail_url'),
                        'og:url': url,
                        'og:site_name': 'YouTube'
                    },
                    'json_ld': None,
                    'oembed': data
                }
            }
            
            logger.info(f"Successfully retrieved YouTube preview for {url}")
            return preview_data
            
        except Exception as e:
            logger.error(f"YouTube oEmbed API failed for {url}: {e}")
            raise

    async def _get_spotify_preview(self, url: str) -> dict:
        try:
            async with httpx.AsyncClient() as client:
                oembed_resp = await client.get(f"https://open.spotify.com/oembed?url={url}", timeout=10)
                oembed_resp.raise_for_status()
                oembed = oembed_resp.json()

                embed_url = oembed.get('iframe_url', '').replace('?utm_source=oembed', '')
                if embed_url:
                    embed_resp = await client.get(embed_url, timeout=10)
                    embed_html = embed_resp.text

                    artists_match = re.search(r'"artists":\[([^\]]+)\]', embed_html)
                    artists = []
                    if artists_match:
                        artist_names = re.findall(r'"name":"([^"]+)"', artists_match.group(1))
                        artists = artist_names

                    duration_match = re.search(r'"duration":(\d+)', embed_html)
                    duration_ms = int(duration_match.group(1)) if duration_match else None

                    release_match = re.search(r'"releaseDate":\{"isoString":"([^"]+)"', embed_html)
                    release_date = release_match.group(1)[:10] if release_match else None

            content_type = 'music'
            if '/track/' in url:
                content_type = 'music.song'
            elif '/album/' in url:
                content_type = 'music.album'
            elif '/playlist/' in url:
                content_type = 'music.playlist'
            elif '/artist/' in url:
                content_type = 'music.musician'
            elif '/show/' in url or '/episode/' in url:
                content_type = 'music.podcast'

            artist_str = ', '.join(artists) if artists else None
            title = oembed.get('title', '')

            if '/track/' in url and artist_str:
                parts = [f"A song by {artist_str}"]
                if duration_ms:
                    mins, secs = divmod(duration_ms // 1000, 60)
                    if mins and secs:
                        parts.append(f"{mins} min {secs} sec long")
                    elif mins:
                        parts.append(f"{mins} min long")
                    else:
                        parts.append(f"{secs} sec long")
                if release_date:
                    try:
                        dt = datetime.fromisoformat(release_date)
                        parts.append(f"released {dt.strftime('%B %d, %Y').replace(' 0', ' ')}")
                    except:
                        pass
                description = ", ".join(parts) + "."
            elif '/album/' in url:
                description = "Album on Spotify"
            elif '/playlist/' in url:
                description = "Playlist on Spotify"
            elif '/artist/' in url:
                description = "Artist on Spotify"
            elif '/show/' in url:
                description = "Podcast on Spotify"
            elif '/episode/' in url:
                description = "Podcast episode on Spotify"
            else:
                description = "Listen on Spotify"

            preview_data = {
                'status': 'success',
                'url': url,
                'title': title,
                'description': description,
                'image': oembed.get('thumbnail_url'),
                'favicon': 'https://open.spotifycdn.com/cdn/images/favicon32.b64ecc03.png',
                'author': artist_str,
                'keywords': ['music', 'spotify'],
                'language': 'en',
                'metadata': {
                    'opengraph': {
                        'og:type': content_type,
                        'og:title': title,
                        'og:image': oembed.get('thumbnail_url'),
                        'og:url': url,
                        'og:site_name': 'Spotify'
                    },
                    'json_ld': None,
                    'oembed': oembed,
                    'spotify': {
                        'artists': artists,
                        'duration_ms': duration_ms,
                        'release_date': release_date
                    } if any([artists, duration_ms, release_date]) else None
                }
            }

            logger.info(f"Successfully retrieved Spotify preview for {url}")
            return preview_data

        except Exception as e:
            logger.error(f"Spotify oEmbed API failed for {url}: {e}")
            raise

    async def _init_browser(self) -> Tuple[Optional[any], Optional[Browser]]:
        try:
            playwright = await async_playwright().start()
            browser = await playwright.chromium.launch(
                headless=True,
                args=['--no-sandbox', '--disable-setuid-sandbox', '--disable-dev-shm-usage'],
                executable_path=playwright.chromium.executable_path
            )
            return playwright, browser
        except Exception as e:
            logger.error(f"Browser initialization failed: {e}")
            if 'playwright' in locals():
                await playwright.stop()
            raise

    async def close(self):
        if self.redis:
            await self.redis.close()
        if self.browser:
            await self.browser.close()
        if self.playwright:
            await self.playwright.stop()

    async def get_preview(self, url: str, ip_address: str, force_refresh: bool = False,
                         summarizer: bool = False) -> Union[LinkPreview, SummarizedLinkPreview]:
        logger.debug(f"Getting preview with summarizer={summarizer}")

        if self.redis and await self.is_throttled(ip_address):
            return LinkPreview(
                status="failure",
                message="Rate limit exceeded. Please try again later.",
                url=url
            )

        cached_data = None
        if self.redis and not force_refresh:
            cached_data = await self.get_cached_preview(url, summarizer)
            if cached_data:
                await self.update_rate_limit(ip_address, increment=0.2)
                return SummarizedLinkPreview(**cached_data) if summarizer else LinkPreview(**cached_data)

        try:
            preview_data = await self._generate_preview(url, summarizer)
            preview_data['status'] = "success"
            
            await self.update_rate_limit(ip_address)
            
            if self.redis:
                await self.cache_preview(url, preview_data)

            logger.debug(f"Preview data: {preview_data}")
            return SummarizedLinkPreview(**preview_data) if summarizer else LinkPreview(**preview_data)

        except Exception as e:
            logger.error(f"Preview generation failed for {url}: {str(e)}")
            if cached_data:
                cached_data['status'] = "success"
                return SummarizedLinkPreview(**cached_data) if summarizer else LinkPreview(**cached_data)
            return LinkPreview(
                status="failure",
                message=str(e),
                url=url
            )

    async def _get_page_context(self, url: str = None, is_googlebot: bool = False) -> Tuple[Page, BrowserContext]:
        if not self.browser:
            await self.initialize()

        enable_js = url and self._needs_javascript(url)
        if enable_js and not is_googlebot:
            user_agent = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
        else:
            user_agent = (
                'Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)'
                if is_googlebot else Config.USER_AGENT
            )
        
        context = await self.browser.new_context(
            viewport={'width': 1920, 'height': 1080},
            user_agent=user_agent,
            bypass_csp=True,
            java_script_enabled=enable_js,
            extra_http_headers={
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.9',
                'Accept-Encoding': 'gzip, deflate, br',
                'Cache-Control': 'no-cache',
                'Upgrade-Insecure-Requests': '1',
                'Sec-Fetch-Dest': 'document',
                'Sec-Fetch-Mode': 'navigate',
                'Sec-Fetch-Site': 'none',
                'Sec-Fetch-User': '?1'
            } if enable_js else {
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.5',
                'DNT': '1'
            }
        )
        
        page = await context.new_page()
        
        if enable_js:
            logger.debug(f"JavaScript enabled for {url}")
            await page.add_init_script("""
                Object.defineProperty(navigator, 'webdriver', {
                    get: () => undefined,
                });
                
                Object.defineProperty(navigator, 'plugins', {
                    get: () => [1, 2, 3, 4, 5],
                });
                
                Object.defineProperty(navigator, 'languages', {
                    get: () => ['en-US', 'en'],
                });
                
                window.chrome = {
                    runtime: {},
                };
            """)
        
        return page, context

    async def _detect_paywall(self, page: Page) -> bool:
        paywall_indicators = [
            "div[class*='paywall']", "div[class*='subscribe']", "div[id*='paywall']",
            "text='Subscribe to continue reading'", "text='Subscribe to read more'",
            "div.modal", "div[class*='overlay']", 
            "[class*='premium']", "[class*='subscriber-only']"
        ]
        
        for indicator in paywall_indicators:
            element = await page.query_selector(indicator)
            if element and await element.is_visible():
                return True
                
        article_content = await page.query_selector("article") or await page.query_selector("main")
        if article_content:
            content_visible = await article_content.is_visible()
            text_content = await article_content.text_content()
            if not content_visible or len(text_content.strip()) < 500:
                return True
                
        return False

    async def _bypass_paywall(self, page: Page) -> bool:
        try:
            await page.evaluate("""() => {
                const selectors = [
                    '[class*="paywall"]', '[class*="overlay"]', '[class*="modal"]',
                    '[class*="subscribe"]', '[class*="premium"]'
                ];
                selectors.forEach(selector => {
                    document.querySelectorAll(selector).forEach(el => el.remove());
                });
                document.body.style.overflow = 'auto';
            }""")

            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            
            return not await self._detect_paywall(page)
        except Exception as e:
            logger.error(f"Paywall bypass attempt failed: {e}")
            return False

    async def _try_archive_fallback(self, url: str) -> Optional[str]:
        try:
            save_api = WaybackMachineSaveAPI(url)
            archived_url = save_api.newest_snapshot()
            if archived_url:
                logger.info(f"Found archived version: {archived_url}")
                return archived_url
        except Exception as e:
            logger.warning(f"Archive retrieval failed: {e}")
        return None

    async def _get_page_content(self, url: str) -> Tuple[Page, str]:
        page = None
        context = None
        
        try:
            page, context = await self._get_page_context(url)
            
            wait_until = 'networkidle' if self._needs_javascript(url) else 'domcontentloaded'
            timeout = Config.DEFAULT_TIMEOUT * 2000 if self._needs_javascript(url) else Config.DEFAULT_TIMEOUT * 1000
            
            response = await page.goto(url, wait_until=wait_until, timeout=timeout)
            
            if not response or response.status >= 400:
                raise Exception(f"Failed to load page: {response.status if response else 'No response'}")

            if self._needs_javascript(url):
                await page.wait_for_timeout(3000)
                try:
                    await page.wait_for_selector('meta[property="og:title"]', timeout=5000)
                except:
                    pass

            initial_content = await page.content()
            if len(initial_content) < 1000 or await self._detect_paywall(page):
                logger.info("Paywall detected, attempting bypass strategies")
                
                if await self._bypass_paywall(page):
                    logger.info("Paywall bypass successful")
                    return page, await page.content()
                    
                archived_url = await self._try_archive_fallback(url)
                if archived_url:
                    await page.goto(archived_url, wait_until='networkidle')
                    return page, await page.content()
                    
            return page, initial_content
            
        except Exception as e:
            logger.error(f"Content retrieval failed: {e}")
            if page:
                await page.close()
            if context:
                await context.close()
            raise

    async def _clean_and_tokenize_content(self, html_content: str) -> Tuple[str, int]:
        soup = BeautifulSoup(html_content, 'html.parser')

        for tag in ['script', 'style', 'nav', 'footer', 'header', 'aside']:
            for element in soup.find_all(tag):
                element.decompose()

        main_content = (
            soup.find(['article', 'main']) or
            soup.find(attrs={'role': 'main'}) or
            soup.find(class_=lambda x: x and ('content' in x.lower() or 'article' in x.lower())) or
            soup.find('body') or
            soup
        )

        markdown_content = self.h2t.handle(str(main_content))
        logger.debug(f"Markdown: {markdown_content}")
        
        return markdown_content, 0

    async def _generate_preview(self, url: str, summarizer: bool = False) -> dict:
        if self._is_youtube_url(url):
            try:
                youtube_data = await self._get_youtube_preview(url)
                if summarizer:
                    youtube_data['summary'] = await self._generate_ai_summary(
                        f"Title: {youtube_data.get('title', '')}\nDescription: {youtube_data.get('description', '')}"
                    )
                return youtube_data
            except Exception as e:
                logger.warning(f"YouTube oEmbed failed, falling back to browser: {e}")

        if self._is_spotify_url(url):
            try:
                spotify_data = await self._get_spotify_preview(url)
                if summarizer:
                    spotify_data['summary'] = await self._generate_ai_summary(
                        f"Track: {spotify_data.get('title', '')}"
                    )
                return spotify_data
            except Exception as e:
                logger.warning(f"Spotify oEmbed failed, falling back to browser: {e}")

        page = None
        try:
            page, html_content = await self._get_page_content(url)
            
            response = await page.goto(url)
            file_info, is_file = await MimeHandler.analyze_response(response, url)
            if is_file:
                return {
                    'url': url,
                    'title': file_info.get('title', 'Unknown File'),
                    'description': file_info.get('description', ''),
                    'status': 'success'
                }

            metadata = await MetadataExtractor.extract_metadata(page, url)
            preview_data = self._merge_metadata(metadata, url)

            if summarizer:
                markdown_content, _ = await self._clean_and_tokenize_content(html_content)
                summary = await self._generate_ai_summary(markdown_content)
                preview_data['summary'] = summary
                logger.debug(f"Generated summary: {summary}")

            return preview_data
            
        finally:
            if page:
                await page.close()

    def _merge_metadata(self, metadata: dict, url: str) -> dict:
        preview = {
            'status': 'success',
            'url': url,
            'title': metadata['title'],
            'description': (
                metadata['meta'].get('description') or
                metadata.get('description')
            ),
            'image': (
                metadata['opengraph'].get('og:image') or
                metadata.get('image')
            ),
            'favicon': metadata.get('favicon'),
            'author': (
                metadata['meta'].get('author') or
                metadata.get('author')
            ),
            'keywords': metadata['meta'].get('keywords', []),
            'language': metadata['meta'].get('language'),
        }

        meta_model = {}
        if metadata.get('opengraph'):
            meta_model['opengraph'] = metadata['opengraph']
        if metadata.get('json_ld'):
            meta_model['json_ld'] = metadata['json_ld']

        if meta_model:
            preview['metadata'] = meta_model

        return {k: v for k, v in preview.items() if v is not None}

    async def _generate_ai_summary(self, content: str) -> Optional[str]:
        if not content:
            return None

        try:
            cleaned_content = ' '.join(content.split())

            response = await self.aclient.chat.completions.create(
                model=Config.GPT_MODEL,
                messages=[
                    {
                        "role": "system",
                        "content": """Summarize the main points of the content in 2-3 concise but informative sentences, with no more than 50 words. 
                        Focus on key factual content and insights. Maintain the original tone (academic, news, blog, etc).
                        Include any key statistics or data if present. Format as a single paragraph. If no data is returned, or no data is provided, return 'NO_SUMMARY'."""
                    },
                    {"role": "user", "content": cleaned_content}
                ],
                max_tokens=10000,
                temperature=0.4
            )
            summary = response.choices[0].message.content.strip()
            return summary if summary != "NO_SUMMARY" else None

        except Exception as e:
            logger.error(f"AI summary generation failed: {e}")
            return None

    @staticmethod
    @lru_cache(maxsize=1000)
    def _get_cache_key(url: str) -> str:
        return f"preview:{hashlib.sha256(url.encode()).hexdigest()}"

    async def get_cached_preview(self, url: str, summarizer: bool) -> Optional[dict]:
        try:
            cache_key = self._get_cache_key(url)
            if cached_str := await self.redis.get(cache_key):
                cached_data = json.loads(cached_str)
                if bool(cached_data.get('summary')) == summarizer:
                    return cached_data
        except Exception as e:
            logger.error(f"Cache retrieval failed: {e}")
        return None

    async def cache_preview(self, url: str, preview_data: dict):
        try:
            cache_key = self._get_cache_key(url)
            await self.redis.setex(
                cache_key,
                Config.CACHE_TTL,
                json.dumps(preview_data)
            )
        except Exception as e:
            logger.error(f"Cache storage failed: {e}")

    async def is_throttled(self, ip_address: str) -> bool:
        try:
            rate_key = f"rate_limit:{ip_address}"
            current_count = float(await self.redis.get(rate_key) or 0)
            return current_count >= Config.RATE_LIMIT_PER_MINUTE
        except Exception as e:
            logger.error(f"Rate limit check failed for IP {ip_address}: {e}")
            return False

    async def update_rate_limit(self, ip_address: str, increment: float = 1.0):
        try:
            rate_key = f"rate_limit:{ip_address}"
            pipe = self.redis.pipeline()
            await pipe.incrbyfloat(rate_key, increment)
            await pipe.expire(rate_key, 60)
            await pipe.execute()
            
            current_count = float(await self.redis.get(rate_key) or 0)
            logger.debug(f"Rate limit for IP {ip_address}: {current_count}/{Config.RATE_LIMIT_PER_MINUTE}")
        except Exception as e:
            logger.error(f"Rate limit update failed for IP {ip_address}: {e}")
