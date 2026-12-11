"""接口契约：文档覆盖全部入口、区块判别器可读。"""

from __future__ import annotations

from app.main import create_app
from tests import support as S
from app.config import Settings
import json


def _spec() -> dict:
    settings = Settings(
        database_url="postgresql+psycopg://cms@db.internal:5432/site_content",
        db_schema=None,
        site_preview_secret=S.PREVIEW_SECRET,
        site_revalidate_url=S.REVALIDATE_URL,
        site_revalidate_secret=S.REVALIDATE_SECRET,
    )
    return create_app(settings).openapi()


def test_all_required_operations_are_documented():
    spec = _spec()
    operations = {
        (method.upper(), path)
        for path, item in spec["paths"].items()
        for method in item
        if method in {"get", "post", "put", "delete", "patch"}
    }
    required = {
        ("GET", "/api/site-admin/pages"),
        ("POST", "/api/site-admin/pages"),
        ("GET", "/api/site-admin/pages/{page_id}"),
        ("PUT", "/api/site-admin/pages/{page_id}"),
        ("PUT", "/api/site-admin/pages/{page_id}/blocks"),
        ("POST", "/api/site-admin/pages/{page_id}/submit"),
        ("POST", "/api/site-admin/pages/{page_id}/approve"),
        ("POST", "/api/site-admin/pages/{page_id}/reject"),
        ("POST", "/api/site-admin/pages/{page_id}/archive"),
        ("GET", "/api/site-admin/pages/{page_id}/revisions"),
        ("POST", "/api/site-admin/pages/{page_id}/rollback/{version}"),
        ("POST", "/api/site-admin/pages/{page_id}/preview-token"),
        ("POST", "/api/site-admin/pages/{page_id}/revalidate"),
        ("POST", "/api/site-admin/media"),
        ("GET", "/api/site-admin/media"),
        ("GET", "/api/site-pages/{site_id}/{slug}"),
        ("GET", "/api/site-preview/{page_id}"),
    }
    assert required <= operations
    assert len(operations) >= len(required)


def test_block_schema_uses_discriminator():
    spec = _spec()
    components = spec["components"]["schemas"]
    items = components["BlocksPut"]["properties"]["blocks"]["items"]
    discriminator = items["discriminator"]
    assert discriminator["propertyName"] == "block_type"
    assert set(discriminator["mapping"]) == {"hero", "rich_text", "image_gallery", "cta", "faq", "video"}
    for name in discriminator["mapping"].values():
        schema_name = name.rsplit("/", 1)[-1]
        assert components[schema_name]["properties"]["block_type"]["const"] in discriminator["mapping"]


def test_version_field_is_required_on_writes():
    spec = _spec()
    update = spec["components"]["schemas"]["PageUpdate"]
    assert "version" in update["required"]
    blocks = spec["components"]["schemas"]["BlocksPut"]
    assert set(blocks["required"]) == {"version", "blocks"}


def test_spec_is_serialisable_json():
    text = json.dumps(_spec(), ensure_ascii=False)
    assert "/api/site-admin/pages/{page_id}/rollback/{version}" in text
