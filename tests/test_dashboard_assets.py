"""Exercise static dashboard resources in-process without running the app lifespan."""
import re

import pytest
from fastapi.testclient import TestClient

import main


@pytest.fixture
def client():
    return TestClient(main.app, base_url=f"http://{main.HOST}:{main.PORT}")


@pytest.mark.parametrize("path, media_type, marker", [
    ("/font.css?v=be-vietnam-pro-1", "text/css", b"Be Vietnam Pro"),
    ("/ui/device.js?v=8", "text/javascript", b"9r:project"),
    ("/ui/device.png?v=3", "image/png", b"\x89PNG\r\n\x1a\n"),
    ("/ui/device-case.png?v=3", "image/png", b"\x89PNG\r\n\x1a\n"),
    ("/ui/device-board.png?v=3", "image/png", b"\x89PNG\r\n\x1a\n"),
])
def test_local_dashboard_assets(client, path, media_type, marker):
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"].split(";")[0] == media_type
    assert "immutable" in response.headers["cache-control"]
    assert marker in response.content
    assert client.get(path, headers={"Host": "other.example"}).status_code == 403


def test_dashboard_fonts_are_embedded(client):
    css = client.get("/font.css").text
    assert "SIL OPEN FONT LICENSE" in css
    assert "@import" not in css
    sources = re.findall(r"url\(([^)]+)\)", css)
    assert sources and all(src.startswith("data:font/woff2;base64,") for src in sources)


def test_device_bundle_includes_three_license_and_no_source_map(client):
    script = client.get("/ui/device.js").text
    assert "createFingerprintBot" in script
    assert "Three.js Authors" in script and "SPDX-License-Identifier: MIT" in script
    assert "Permission is hereby granted" in script
    assert "THE SOFTWARE IS PROVIDED" in script
    assert "sourceMappingURL" not in script
    assert client.get("/ui/device.js.map").status_code == 404
    assert client.get("/ui/base.html").status_code == 404


def test_dashboard_favicon(client):
    icon = client.get("/favicon.ico")
    assert icon.headers["content-type"] == "image/svg+xml"
    assert "#ff5924" in icon.text
