import io
import struct

import pytest
from kosdic_data import LINE, dib, exchange, pack, scene

import ezkosdic as kos


def test_kos_and_stp_have_identical_records_and_preview(tmp_path):
    from PIL import Image

    metadata = (
        "!Project_Information();\r\n!PI('사업','가나다','1','');\r\n"
        "!Project_Information();\r\n!PI('사업','반복','2','id');\r\n"
        f"!Drawing_Preview_Information();\r\n!DP('도면미리보기','{dib().hex()}','1','');\r\n"
    )
    payload = scene(LINE, metadata=metadata, encoding="cp949")
    tail = b"FILE_SCHEMA\r\n" + metadata.encode("cp949") + b"ENDSEC\r\n"
    raw = pack(payload, tail)
    path = tmp_path / "図面.foo"
    path.write_bytes(raw)
    header = kos.inspect(path)
    assert (
        header.checked == "header"
        and header.version == "1.2"
        and header.library_version == "0.1"
    )
    assert header.has_preview and header.preview_size is None
    assert header.entity_count is None
    assert header.trailer_matches
    assert kos.inspect(raw) == header
    doc = kos.readfile(path)
    assert doc.trailer == tail and doc.stp_bytes == payload
    assert doc.info.encoding == "cp949" and doc.info.member == "inner.stp"
    assert doc.info.schema == "KOSDIC" and doc.info.checked == "references"
    assert doc.info.container == "kos"
    assert doc.info.preview_size == (2, 1)
    assert [v.value for v in doc.info.metadata if v.key == "사업"] == ["가나다", "반복"]
    assert doc.info.metadata[1].user_id == "id"
    assert not doc.diagnostics
    image = Image.open(io.BytesIO(doc.preview_png())).convert("RGB")
    assert image.size == (2, 1)
    assert image.getpixel((0, 0)) == (0, 0, 0) and image.getpixel((1, 0)) == (255, 0, 0)
    plain = kos.loads(doc.stp_bytes)
    assert plain.info.container == "stp" and plain.info.trailer_matches is None
    assert plain.header == doc.header
    assert plain.info.metadata == doc.info.metadata
    assert tuple(plain.entities()) == tuple(doc.entities())
    assert plain.to_drawing().entities == doc.to_drawing().entities
    assert kos.loads(raw, preview=False).preview_png() is None
    wrong = kos.loads(raw + b"junk")
    assert not wrong.info.trailer_matches
    assert wrong.info.metadata == header.metadata
    assert "trailer-mismatch" in {d.code for d in wrong.diagnostics}


def test_multiblock_metadata_and_source_spans():
    payload = exchange(
        "#1=FOO('a;''b',#2,#2,LENGTH_MEASURE(10.),.T.,$,*);#2=(BAR()BAZ(1));",
        metadata="/*" + "abcdef" * 16000 + "*/",
    )
    doc = kos.loads(pack(payload))
    assert doc.ids() == (1, 2) and doc.ids("bar") == doc.ids("BAZ") == (2,)
    assert len(doc) == 2 and doc.info.complex_count == 1
    assert doc.info.record_counts == {"FOO": 1, "BAR": 1, "BAZ": 1}
    record = doc.entity(1)
    assert doc.raw_entity(1) == payload[record.start : record.end]
    assert record.record("Foo").parameters == (
        "a;'b",
        kos.Reference(2),
        kos.Reference(2),
        kos.Record("LENGTH_MEASURE", (10.0,)),
        kos.Enumeration("T"),
        kos.Marker.UNSET,
        kos.Marker.DERIVED,
    )
    assert record.references == (2, 2) and doc.entity(2).referenced_by == (1,)
    assert doc.entity(2).complex
    assert doc.entity(2).record("unknown") is None
    assert doc.info.reference_count == 2
    with pytest.raises(KeyError):
        doc.entity(12)


@pytest.mark.parametrize(
    "schema",
    ["AUTOMOTIVE_DESIGN", "AP242", "IFC4", "ASSOCIATIVE_DRAUGHTING", "KOSDIC_OTHER"],
)
def test_other_step_schemas_are_not_kosdic(schema):
    for data in [exchange(schema=schema), pack(exchange(schema=schema))]:
        with pytest.raises(kos.ParseError, match="FILE_SCHEMA"):
            kos.inspect(data)
        with pytest.raises(kos.ParseError, match="FILE_SCHEMA"):
            kos.loads(data, strict=False)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"MSCF",
        b"not a cabinet",
        pack(exchange(), name=b"../x.stp"),
        pack(exchange())[:-1],
        exchange()[:-8],
        exchange() + b"extraneous",
        exchange("#12=A();#12=B();"),
        exchange("#1=E(1.E999);"),
        exchange().replace(b"FILE_SCHEMA", b"NO_SCHEMA"),
        exchange().replace(b"DATA;\n\nENDSEC;", b""),
    ],
)
def test_invalid_files(data):
    with pytest.raises(kos.ParseError):
        kos.loads(data)


def test_header_only_and_dangling_reference():
    bad = exchange("#4=FOO(#5,#6,#7);")
    assert kos.inspect(bad).checked == "header"
    with pytest.raises(kos.ParseError, match="undefined"):
        kos.loads(bad)
    result = kos.loads(bad, strict=False)
    assert result.info.checked == "partial"
    assert [d.entity_id for d in result.diagnostics] == [4, 4, 4]
    assert result.entity(4).references == (5, 6, 7)
    assert result.diagnostics[0].offset == result.entity(4).start
    malformed = exchange().replace(b"DATA;", b"DATA;#1=X(")
    assert kos.inspect(malformed).checked == "header"
    with pytest.raises(kos.ParseError):
        kos.loads(malformed, strict=False)


def test_malformed_previews_leave_geometry_available():
    for invalid in (
        b"\x01",
        dib()[:-6],
        dib()[:4] + struct.pack("<I", 1_000_000_000) + dib()[8:],
    ):
        meta = f"!DP('도면미리보기','{invalid.hex()}','1','');"
        doc = kos.loads(scene(LINE, metadata=meta, encoding="utf8"))
        assert doc.info.has_preview and doc.preview_png() is None
        assert doc.diagnostics[0].code == "invalid-preview"
        assert len(doc.to_drawing().entities) == 1


def test_decoding_retains_bad_literal_and_reports_byte_offset():
    payload = exchange(r"#1=TEXT_LITERAL('','\X2\FFFFD800\X0\');")
    result = kos.loads(payload)
    issue = result.diagnostics[0]
    assert issue.code == "invalid-string-escape" and issue.entity_id == 1
    assert payload[issue.offset : issue.offset + 4] == b"'\\X2"
    assert result.stp_bytes == payload
    with pytest.raises(ValueError, match="encoding"):
        kos.loads(payload, encoding="unknown")


def test_unknown_version_and_missing_header_record():
    payload = exchange(version="9.0").replace(b"FILE_DESCRIPTION", b"EXTRA_HEADER")
    with pytest.raises(kos.ParseError, match="FILE_DESCRIPTION"):
        kos.loads(payload)
    doc = kos.loads(payload, strict=False)
    assert doc.info.version == "9.0"
    assert {d.code for d in doc.diagnostics} == {"missing-header", "unverified-version"}
    assert doc.header[0].name == "EXTRA_HEADER"


@pytest.mark.parametrize(
    "bad_schema",
    [
        b"FILE_SCHEMA(('KOSDIC'),('ANOTHER'));",
        b"FILE_SCHEMA(('KOSDIC','ANOTHER'));",
        b"FILE_SCHEMA(('KOSDIC'));FILE_SCHEMA(('KOSDIC'));",
        b"FILE_SCHEMA(('ANOTHER'));",
    ],
)
def test_spurious_kosdic_in_comments_or_extra_arguments_is_rejected(bad_schema):
    data = exchange().replace(b"FILE_SCHEMA (('KOSDIC'));", bad_schema)
    with pytest.raises(kos.ParseError, match="FILE_SCHEMA"):
        kos.inspect(data)
    with pytest.raises(kos.ParseError, match="FILE_SCHEMA"):
        kos.loads(data, strict=False)
