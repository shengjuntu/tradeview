"""Verify the packaged console without a configured provider or any database."""
from pathlib import Path
import unittest

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from trade_view.server.routes.console import WEB_DIR, router


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(router)
        app.mount('/static', StaticFiles(directory=WEB_DIR), name='static')
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()

    def test_console_routes_work_without_data_or_provider(self):
        for path in ('/', '/console', '/console/'):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn('text/html', response.headers['content-type'])
            self.assertIn('数据服务控制台', response.text)
            self.assertEqual(response.headers['cache-control'], 'no-cache')

    def test_packaged_assets_are_served_without_build(self):
        for path, content_type in (('console.css', 'text/css'), ('console.js', 'javascript')):
            response = self.client.get('/static/' + path)
            self.assertEqual(response.status_code, 200)
            self.assertIn(content_type, response.headers['content-type'])
            self.assertGreater(len(response.content), 1000)

    def test_console_cannot_serve_files_outside_web_root(self):
        response = self.client.get('/static/%2e%2e/routes/console.py')
        self.assertEqual(response.status_code, 404)


if __name__ == '__main__':
    unittest.main()
