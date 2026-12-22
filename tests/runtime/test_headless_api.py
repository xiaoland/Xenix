import pytest


def test_openapi_describes_workspace_operations_and_dataset_handoff(app_paths):
    pytest.importorskip("fastapi")
    from xenix.headless import create_app

    spec = create_app(paths=app_paths, token="x" * 24).openapi()
    for path, methods in spec["paths"].items():
        if not path.startswith("/v1/"):
            continue
        for method, operation in methods.items():
            assert operation["security"], (method, path)
            success = next(value for code, value in operation["responses"].items() if code.startswith("2"))
            for media in success["content"].values():
                assert media["schema"], (method, path)

    upload = spec["paths"]["/v1/datasets"]["post"]
    assert upload["requestBody"]["content"]["application/octet-stream"]["schema"]["format"] == "binary"
    schemas = spec["components"]["schemas"]
    entry = schemas["DatasetUpload"]["properties"]["datasets"]["items"]["$ref"].split("/")[-1]
    identifier = schemas[entry]["properties"]["dataset_id"]
    assert identifier["type"] == schemas["TurnInput"]["properties"]["dataset_ids"]["items"]["type"] == "integer"
    assert "source_path" not in schemas["DatasetListing"]["properties"]
