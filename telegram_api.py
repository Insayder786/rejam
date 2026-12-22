import json
import secrets
import urllib.error
import urllib.request


class APIError(Exception):
    def __init__(self, code, retry_after=5, description=''):
        self.code, self.description = code, description
        self.retry_after = min(max(int(retry_after), 1), 60)
        super().__init__('Telegram javob kodi: %s' % code)

    @property
    def temporary(self):
        """Tarmoq uzilishi, limit yoki Telegram serveri xatosi: birozdan keyin qayta yuborish mumkin."""
        return self.code in ('network', 429) or (isinstance(self.code, int) and self.code >= 500)


class Telegram:
    def __init__(self, token):
        self.base = 'https://api.telegram.org/bot' + token + '/'
        self.files = 'https://api.telegram.org/file/bot' + token + '/'

    def download(self, file_id, limit=5_000_000):
        path = self.call('getFile', file_id=file_id)['file_path']
        try:
            with urllib.request.urlopen(self.files + path, timeout=20) as response:
                return response.read(limit)
        except (urllib.error.URLError, TimeoutError, OSError):
            raise APIError('network') from None  # Token URL ichida: asl xato chiqarilmaydi.

    def send_file(self, chat_id, name, data, caption=''):
        edge = secrets.token_hex(16)
        parts = b''
        for key, value in (('chat_id', str(chat_id)), ('caption', caption)):
            parts += ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (edge, key, value)).encode()
        parts += ('--%s\r\nContent-Disposition: form-data; name="document"; filename="%s"\r\n'
                  'Content-Type: application/octet-stream\r\n\r\n' % (edge, name)).encode()
        parts += data + ('\r\n--%s--\r\n' % edge).encode()
        return self._open(urllib.request.Request(self.base + 'sendDocument', data=parts, headers={
            'Content-Type': 'multipart/form-data; boundary=' + edge}), 60)

    def call(self, method, **params):
        req = urllib.request.Request(self.base + method,
            data=json.dumps(params).encode(), headers={'Content-Type': 'application/json'})
        return self._open(req, 20)

    def _open(self, req, timeout):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                body = json.load(response)
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read())
            except (ValueError, OSError):
                raise APIError(exc.code) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            # Token URL ichida: xatoda URL yoki asl exceptionni chiqarmang.
            raise APIError('network') from None
        if not body.get('ok'):
            raise APIError(body.get('error_code', 'unknown'),
                           body.get('parameters', {}).get('retry_after', 5), body.get('description', ''))
        return body['result']
