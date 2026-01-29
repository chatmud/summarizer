from typing import Dict, Tuple
import os
import humanize
from urllib.parse import urlparse
from datetime import datetime

class MimeHandler:
    FILE_TYPE_DESCRIPTIONS = {
        'application/pdf': 'PDF Document',
        'application/msword': 'Microsoft Word Document',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'Microsoft Word Document',
        'application/vnd.ms-excel': 'Microsoft Excel Spreadsheet',
        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': 'Microsoft Excel Spreadsheet',
        'application/vnd.ms-powerpoint': 'Microsoft PowerPoint Presentation',
        'application/vnd.openxmlformats-officedocument.presentationml.presentation': 'Microsoft PowerPoint Presentation',
        'image/jpeg': 'JPEG Image',
        'image/png': 'PNG Image',
        'image/gif': 'GIF Image',
        'image/webp': 'WebP Image',
        'image/svg+xml': 'SVG Image',
        'video/mp4': 'MP4 Video',
        'video/webm': 'WebM Video',
        'audio/mpeg': 'MP3 Audio',
        'audio/wav': 'WAV Audio',
        'application/zip': 'ZIP Archive',
        'application/x-rar': 'RAR Archive',
        'application/x-tar': 'TAR Archive',
        'application/gzip': 'GZIP Archive',
        'text/plain': 'Text File',
        'text/csv': 'CSV File',
        'application/json': 'JSON File',
        'text/xml': 'XML File',
        'text/markdown': 'Markdown File',
    }

    @staticmethod
    async def analyze_response(response, url: str) -> Tuple[Dict, bool]:
        headers = response.headers
        content_type = headers.get('content-type', '').split(';')[0].lower()
        content_length = headers.get('content-length')
        last_modified = headers.get('last-modified')
        
        filename = MimeHandler._get_filename(url, headers)

        is_file = (
            content_type not in ['text/html', 'application/xhtml+xml'] or
            'content-disposition' in headers
        )

        if not is_file:
            return {}, False

        info = {
            'title': filename,
            'file_type': MimeHandler.FILE_TYPE_DESCRIPTIONS.get(
                content_type, 
                content_type.split('/')[-1].upper() + ' File'
            )
        }

        if content_length:
            info['size'] = humanize.naturalsize(int(content_length))

        if last_modified:
            try:
                modified_date = datetime.strptime(last_modified, '%a, %d %b %Y %H:%M:%S %Z')
                info['last_modified'] = modified_date.strftime('%Y-%m-%d %H:%M:%S')
            except (ValueError, TypeError):
                pass

        description_parts = [
            f"Type: {info['file_type']}"
        ]
        if 'size' in info:
            description_parts.append(f"Size: {info['size']}")
        if 'last_modified' in info:
            description_parts.append(f"Last Modified: {info['last_modified']}")

        info['description'] = ' | '.join(description_parts)

        return info, True

    @staticmethod
    def _get_filename(url: str, headers: Dict) -> str:
        if 'content-disposition' in headers:
            cd = headers['content-disposition']
            if 'filename=' in cd:
                return cd.split('filename=')[-1].strip('"\'')

        path = urlparse(url).path
        if path and '/' in path:
            return os.path.basename(path)

        return 'Untitled File'
