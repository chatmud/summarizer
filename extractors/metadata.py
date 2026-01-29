import re
from typing import Optional
from bs4 import BeautifulSoup
import extruct

class MetadataExtractor:
    @staticmethod
    async def extract_metadata(page, url: str) -> dict:
        html = await page.content()
        soup = BeautifulSoup(html, 'html.parser')
        title = await page.title()

        js_metadata = await page.evaluate("""() => {
            const data = {
                meta: {},
                opengraph: {}
            };
            
            document.querySelectorAll('meta').forEach(tag => {
                const name = tag.getAttribute('name');
                const property = tag.getAttribute('property');
                const content = tag.getAttribute('content');
                
                if (property?.startsWith('og:') && content) {
                    data.opengraph[property] = content;
                } else if (name && content) {
                    if (['description', 'keywords', 'author', 'language'].includes(name)) {
                        data.meta[name] = content;
                    }
                }
            });
            
            const icons = Array.from(document.querySelectorAll('link[rel*="icon"]'))
                .map(link => ({
                    href: link.href,
                    sizes: link.getAttribute('sizes') || ''
                }))
                .sort((a, b) => {
                    const aSize = parseInt(a.sizes.split('x')[0]) || 0;
                    const bSize = parseInt(b.sizes.split('x')[0]) || 0;
                    return bSize - aSize;
                });
            
            data.favicon = icons[0]?.href || '/favicon.ico';
            
            return data;
        }""")

        structured_data = extruct.extract(
            html,
            base_url=str(url),
            syntaxes=['json-ld'],
            uniform=True
        )

        fallback = MetadataExtractor.extract_fallback_metadata(html, soup)

        return {
            'title': title or fallback['title'],
            'url': str(url),
            'meta': {
                'description': js_metadata['meta'].get('description') or fallback.get('description'),
                'keywords': js_metadata['meta'].get('keywords'),
                'author': js_metadata['meta'].get('author') or fallback.get('author'),
                'language': (
                    js_metadata['meta'].get('language') or 
                    soup.find('html').get('lang') or 
                    MetadataExtractor.get_content_language(soup)
                )
            },
            'opengraph': js_metadata.get('opengraph', {}),
            'favicon': js_metadata.get('favicon'),
            'json_ld': structured_data.get('json-ld', [])[0] if structured_data.get('json-ld') else None,
            'image': js_metadata.get('opengraph', {}).get('og:image') or fallback.get('image'),
            'description': js_metadata.get('opengraph', {}).get('og:description') or fallback.get('description')
        }

    @staticmethod
    def extract_fallback_metadata(html: str, soup: BeautifulSoup) -> dict:
        metadata = {}

        h1 = soup.find('h1')
        title_tag = soup.find('title')
        metadata['title'] = (
            (h1.text.strip() if h1 else None) or
            (title_tag.text.strip() if title_tag else None) or
            'Untitled Page'
        )

        meta_desc = soup.find('meta', {'name': 'description'})
        first_paragraphs = ' '.join(p.text.strip() for p in soup.find_all('p', limit=2))
        metadata['description'] = (
            (meta_desc.get('content') if meta_desc else None) or
            (first_paragraphs if first_paragraphs.strip() else None)
        )

        metadata['image'] = MetadataExtractor.find_main_image(soup)

        meta_author = soup.find('meta', {'name': 'author'})
        author_elem = soup.find(class_=re.compile(r'author|byline', re.I))
        metadata['author'] = (
            (meta_author.get('content') if meta_author else None) or
            (author_elem.text.strip() if author_elem else None)
        )

        return metadata

    @staticmethod
    def find_main_image(soup: BeautifulSoup) -> Optional[str]:
        for img in soup.find_all('img', limit=5):
            src = img.get('src')
            if not src or any(skip in src.lower() for skip in ['avatar', 'logo', 'icon']):
                continue

            width = img.get('width')
            height = img.get('height')
            if width and height:
                try:
                    if int(width) >= 200 and int(height) >= 200:
                        return src
                except (ValueError, TypeError):
                    continue
            else:
                return src
        return None

    @staticmethod
    def get_content_language(soup: BeautifulSoup) -> Optional[str]:
        lang_meta = soup.find('meta', {'http-equiv': 'content-language'})
        return lang_meta.get('content') if lang_meta else None
