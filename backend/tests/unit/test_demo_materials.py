from backend.app.domain.enums import SourceType
from backend.app.infrastructure.files.demo_materials import load_demo_materials


async def test_demo_bundle_contains_real_materials_and_verified_images() -> None:
    bundle = await load_demo_materials()
    assert len({topic.category for topic in bundle.topics}) >= 3
    images = []
    for topic in bundle.topics:
        assert any(m.type == SourceType.ARTICLE and m.license for m in topic.materials)
        for material in topic.materials:
            if material.type == SourceType.FACT:
                assert material.metadata["statement_id"]
                assert material.metadata["references"]
            if material.type == SourceType.IMAGE:
                assert material.author and material.license
                assert material.metadata["attribution"]
                images.append(material)
    assert len(images) >= 2
