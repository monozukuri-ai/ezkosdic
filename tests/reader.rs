use cab::{CabinetBuilder, CompressionType};
use ezkosdic::{inspect, parse, Error, Options, Value};
use std::io::{Cursor, Write};

fn stp(body: &str, extra: &str) -> Vec<u8> {
    format!(
        "ISO-10303-21; HEADER; /* test ; ENDSEC; */
    FILE_DESCRIPTION(('Example'),'2;1');
    FILE_NAME('my; drawing','2024-01-01',(''),('KOSDIC : 1.2','KOSDIC Library : 1.1'),'','','');
    FILE_SCHEMA (('KOSDIC'));
    {extra}ENDSEC;
    DATA;{body}ENDSEC;
    END-ISO-10303-21;\n"
    )
    .into_bytes()
}

fn pack(stp: &[u8], name: &str) -> Vec<u8> {
    let mut builder = CabinetBuilder::new();
    builder.add_folder(CompressionType::MsZip).add_file(name);
    let mut cabinet = builder.build(Cursor::new(Vec::new())).unwrap();
    cabinet
        .next_file()
        .unwrap()
        .unwrap()
        .write_all(stp)
        .unwrap();
    cabinet.finish().unwrap().into_inner()
}

#[test]
fn single_and_multi_block_round_trip() {
    let extra = "!Drawing_Information();\r\n!DI('test','value','1','');\r\n";
    for n in [12, 72000] {
        let raw = stp(&format!("#12=A('{}');", "a".repeat(n)), extra);
        let mut kos = pack(&raw, "member.StP");
        kos.extend_from_slice(format!("FILE_SCHEMA\r\n{extra}ENDSEC\r\n").as_bytes());
        let doc = parse(kos.clone(), Options::default()).unwrap();
        assert_eq!(doc.info.trailer_matches, Some(true));
        assert_eq!(doc.stp(), raw);
        assert_eq!(doc.info.name.as_deref(), Some("my; drawing"));
        assert_eq!(doc.info.version.as_deref(), Some("1.2"));
        assert_eq!(doc.info.library_version.as_deref(), Some("1.1"));
        assert_eq!(doc.info.metadata[0].value.as_deref(), Some("value"));
        assert!(doc.info.diagnostics.is_empty());
        kos.pop();
        let changed = parse(kos, Options::default()).unwrap();
        assert_eq!(changed.info.trailer_matches, Some(false));
        assert_eq!(changed.info.diagnostics[0].code, "trailer-mismatch");
        assert_eq!(doc.stp(), changed.stp());
    }
}

#[test]
fn preserves_partial_entities_literals_and_order() {
    let bytes = stp(
        "#20=(A(#10,$,*,(1,2.,.T.))B(PARAMETER_VALUE(4.0),#10));#10=FOO('a;''#42');",
        "",
    );
    let doc = parse(bytes, Options::default()).unwrap();
    let first = doc.entity(20).unwrap();
    assert!(first.complex);
    assert_eq!(first.references, vec![10, 10]);
    assert_eq!(doc.entity(10).unwrap().referenced_by, vec![20]);
    assert!(matches!(first.records[0].parameters[1], Value::Unset));
    assert!(matches!(first.records[0].parameters[2], Value::Derived));
    assert_eq!(first.record("B").unwrap().number(0), Some(4.0));
    assert_eq!(doc.raw_entity(10).unwrap(), b"#10=FOO('a;''#42');");
    assert_eq!(doc.record(10, "FOO").unwrap().string(0), Some("a;'#42"));
}

#[test]
fn header_only_and_strict_recovery_are_distinct() {
    let data = stp("#1=E(#2);", "");
    assert_eq!(
        inspect(data.clone(), Options::default()).unwrap().checked,
        "header"
    );
    assert!(parse(data.clone(), Options::default()).is_err());
    let doc = parse(
        data,
        Options {
            strict: false,
            ..Options::default()
        },
    )
    .unwrap();
    assert_eq!(doc.info.checked, "partial");
    assert_eq!(doc.info.diagnostics[0].entity_id, Some(1));
    assert_eq!(doc.entity(1).unwrap().references, vec![2]);
    let mut truncated = stp("#1=E();", "");
    truncated.truncate(truncated.len() - 30);
    assert!(inspect(truncated.clone(), Options::default()).is_ok());
    assert!(parse(truncated, Options::default()).is_err());
}

#[test]
fn rejects_invalid_containers_and_invalid_step() {
    let bytes = stp("", "");
    let packed = pack(&bytes, "x.stp");
    for cutoff in [0, 4, 8, 12, 15, 35, packed.len() - 1] {
        assert!(parse(packed[..cutoff].to_vec(), Options::default()).is_err());
    }
    for name in ["../a.stp", "C:\\out.stp", "x.dwg"] {
        assert!(parse(pack(&bytes, name), Options::default()).is_err());
    }
    for pos in [8, 16, 26, 28, 30, 36, 40, 42, 44, 48] {
        let mut broken = packed.clone();
        broken[pos] = 255;
        assert!(parse(broken, Options::default()).is_err(), "at {pos}");
    }
    for body in ["#1=E();#1=E();", "#1=E(1.0E+999);", "#1=E('oops);"] {
        assert!(parse(stp(body, ""), Options::default()).is_err());
    }
    let deep = format!("#1=E({}0{});", "(".repeat(70), ")".repeat(70));
    assert!(matches!(
        parse(stp(&deep, ""), Options::default()),
        Err(Error::Limit(_))
    ));
    let other = String::from_utf8(bytes)
        .unwrap()
        .replace("(('KOSDIC'))", "(('AP214')) /* KOSDIC */");
    assert!(matches!(
        inspect(other.into_bytes(), Options::default()),
        Err(Error::Header(_))
    ));
}

#[test]
fn handles_double_directives_across_lines_and_regular_escapes() {
    let doc = parse(
        stp(
            r"#2=TEXT_LITERAL_WITH_EXTENT('','\\X2\\C2
E4\\X0\\\X\B1\X2\B0B4\X0\ \\path \X4\0001F680\X0\');#3=OTHER('\\X2\\C2E4\\X0\\');",
            "",
        ),
        Options::default(),
    )
    .unwrap();
    assert_eq!(
        doc.record(2, "TEXT_LITERAL_WITH_EXTENT").unwrap().string(1),
        Some("실±내 \\path 🚀")
    );
    assert_eq!(
        doc.record(3, "OTHER").unwrap().string(0),
        Some(r"\X2\C2E4\X0\")
    );
}
