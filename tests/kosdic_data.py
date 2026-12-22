"""Small, authored data for repeatable tests. No external CAD files."""

import struct
import zlib


def exchange(body="", *, metadata="", encoding="ascii", schema="KOSDIC", version="1.2"):
    return (
        f"""ISO-10303-21;
HEADER;
/* KOSDIC FILE_SCHEMA(('KOSDIC')); */
FILE_DESCRIPTION(('Example'),'2;1');
FILE_NAME('Demo','2020-01-01',(''),('KOSDIC : {version}','KOSDIC Library : 0.1'),'','example','');
FILE_SCHEMA (('{schema}'));
{metadata}ENDSEC;
DATA;
{body}
ENDSEC;
END-ISO-10303-21;
"""
    ).encode(encoding)


def pack(stp: bytes, tail=b"", name=b"inner.stp"):
    file = struct.pack("<IIHHHH", len(stp), 0, 0, 0, 0, 0) + name + b"\0"
    parts = []
    for i in range(0, len(stp), 32768):
        raw = stp[i : i + 32768]
        compressor = zlib.compressobj(wbits=-15, zdict=stp[max(0, i - 32768) : i])
        packed = b"CK" + compressor.compress(raw) + compressor.flush()
        parts.append(struct.pack("<IHH", 0, len(packed), len(raw)) + packed)
    blocks = b"".join(parts)
    folder = struct.pack("<IHH", 44 + len(file), len(parts), 1)
    header = struct.pack(
        "<4sIIIIIBBHHHHH",
        b"MSCF",
        0,
        44 + len(file) + len(blocks),
        0,
        44,
        0,
        3,
        1,
        1,
        1,
        0,
        0,
        0,
    )
    return header + folder + file + blocks + tail


def dib():
    """A 2x1 RLE8 DIB with a black and a red pixel."""
    encoded = b"\x01\x00\x01\x01\x00\x00\x00\x01"
    header = struct.pack("<IiiHHIIiiII", 40, 2, 1, 1, 8, 1, len(encoded), 0, 0, 2, 0)
    return header + bytes.fromhex("000000000000ff00") + encoded


def scene(
    additions,
    items="#101",
    *,
    root="#25",
    origin="#4",
    target="#3",
    scale="1.,1.",
    hidden="",
    metadata="",
    layer_flags=".T.,.T.",
    encoding="ascii",
    extra_sheet="",
):
    """IDs 1..49 are reserved for the root, view and styles."""
    return exchange(
        f"""
#1=CARTESIAN_POINT('',(0.,0.));
#2=DIRECTION('',(1.,0.));
#3=AXIS2_PLACEMENT_2D('',#1,#2);
#4=PLANAR_BOX('',120.,80.,#3);
#5=COMPOSITE_CURVE('',(),.U.);
#6=CAMERA_MODEL_D2_SHAPE_CLIPPING('',#4,.T.,#5);
#7=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));
#8=(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.));
#9=(GEOMETRIC_REPRESENTATION_CONTEXT(2)GLOBAL_UNIT_ASSIGNED_CONTEXT((#7,#8))REPRESENTATION_CONTEXT('','2D'));
#10=PRESENTATION_VIEW('',(#11),#9);
#11=CAMERA_IMAGE_2D_WITH_SCALE('',#12,#4);
#12=CAMERA_USAGE(#6,#20);
#13=CAMERA_USAGE(#3,#10);
#14=MAPPED_ITEM('',#13,#3);
#15=DRAWING_SHEET_REVISION('Main',(#14{extra_sheet}),#9,'');
#16=PRESENTATION_SIZE(#15,#4);
#20=DRAUGHTING_MODEL('',({root}),#9);
#21=DRAUGHTING_MODEL('Unit',({items}),#9);
#22=REPRESENTATION_MAP({origin},#21);
#23=SYMBOL_TARGET('',{target},{scale});
#24=MAPPED_ITEM('',#22,#23);
#25=STYLED_ITEM('0',(#35),#24);
#30=PRE_DEFINED_COLOUR('green');
#31=PRE_DEFINED_CURVE_FONT('continuous');
#32=CURVE_STYLE('',#31,POSITIVE_LENGTH_MEASURE(0.25),#30);
#33=PRE_DEFINED_COLOUR('red');
#34=CURVE_STYLE('',#31,POSITIVE_LENGTH_MEASURE(0.5),#33);
#35=PRESENTATION_STYLE_ASSIGNMENT((#34,#36));
#36=STYLE_ASSIGNMENT_BY_LAYER((.LINE_COLOUR.,.LINE_THICKNESS.));
#37=PRESENTATION_LAYER_ASSIGNMENT('Edges',$,({items}));
#38=LAYER_PROPERTIES(.F.,$,1,#37,{layer_flags});
#39=LAYER_STYLE_ASSIGNMENT(#38,(#32));
#40=INVISIBILITY(({hidden}));
{additions}
""",
        metadata=metadata,
        encoding=encoding,
    )


LINE = """
#100=POLYLINE('',(#1,#102));
#101=STYLED_ITEM('Edges',(#35),#100);
#102=CARTESIAN_POINT('',(3.,4.));
"""

ARC = """
#100=CIRCLE('',#3,2.);
#101=STYLED_ITEM('Edges',(#35),#102);
#102=TRIMMED_CURVE('',#100,(PARAMETER_VALUE(4.71238898038469)),(PARAMETER_VALUE(1.5707963267948966)),.T.,.PARAMETER.);
"""

TEXT = r"""
#100=TEXT_LITERAL_WITH_EXTENT('key;value','\\X2\\C2E4
C678\\X0\\\X\B1',#107,'middleline centre',.RIGHT.,#104,#105);
#101=(ANNOTATION_OCCURRENCE()REPRESENTATION_ITEM('Edges;T')STYLED_ITEM((#102),#100));
#102=PRESENTATION_STYLE_ASSIGNMENT((#103));
#103=(TEXT_STYLE('Plain',#109)TEXT_STYLE_WITH_BOX_CHARACTERISTICS((BOX_HEIGHT(2.),BOX_WIDTH(1.5),BOX_SLANT_ANGLE(0.),BOX_ROTATE_ANGLE(0.))));
#104=EXTERNALLY_DEFINED_TEXT_FONT(IDENTIFIER('Example.ttf'),#106);
#105=PLANAR_EXTENT('',8.,2.);
#106=EXTERNAL_SOURCE(IDENTIFIER('local'));
#107=AXIS2_PLACEMENT_2D('',#108,#110);
#108=CARTESIAN_POINT('',(3.,4.));
#109=TEXT_STYLE_FOR_DEFINED_FONT(#33);
#110=DIRECTION('',(0.,1.));
"""

FILL = """
#100=ANNOTATION_FILL_AREA('',(#102,#103));
#101=(ANNOTATION_FILL_AREA_OCCURRENCE($)REPRESENTATION_ITEM('Edges')STYLED_ITEM((#104),#100));
#102=POLYLINE('',(#1,#111,#112,#113,#1));
#103=CIRCLE('',#110,1.);
#104=PRESENTATION_STYLE_ASSIGNMENT((#105));
#105=FILL_AREA_STYLE('',(#106));
#106=FILL_AREA_STYLE_COLOUR('',#30);
#107=STYLED_ITEM('Edges',(#35),#102);
#109=CARTESIAN_POINT('',(2.,2.));
#110=AXIS2_PLACEMENT_2D('',#109,#2);
#111=CARTESIAN_POINT('',(4.,0.));
#112=CARTESIAN_POINT('',(4.,4.));
#113=CARTESIAN_POINT('',(0.,4.));
"""

# One dimension with two inverse terminator references and associated
# text. The measured value intentionally differs from the displayed label.
DIMENSION = """
#101=(DIMENSION_CURVE_DIRECTED_CALLOUT()DRAUGHTING_CALLOUT((#102,#103,#104))DRAUGHTING_ELEMENTS()GEOMETRIC_REPRESENTATION_ITEM()LINEAR_DIMENSION()REPRESENTATION_ITEM('Edges'));
#102=(PROJECTION_CURVE()REPRESENTATION_ITEM('T')STYLED_ITEM((#35),#105));
#103=(PROJECTION_CURVE()REPRESENTATION_ITEM('T')STYLED_ITEM((#35),#106));
#104=(DIMENSION_CURVE()REPRESENTATION_ITEM('T;T')STYLED_ITEM((#35),#107));
#105=POLYLINE('',(#110,#112));
#106=POLYLINE('',(#111,#113));
#107=POLYLINE('',(#114,#115));
#110=CARTESIAN_POINT('',(10.,10.));
#111=CARTESIAN_POINT('',(70.,10.));
#112=CARTESIAN_POINT('',(10.,25.));
#113=CARTESIAN_POINT('',(70.,25.));
#114=CARTESIAN_POINT('',(10.,23.));
#115=CARTESIAN_POINT('',(70.,23.));
#116=CARTESIAN_POINT('',(40.,26.));
#117=DIRECTION('',(-1.,0.));
#118=AXIS2_PLACEMENT_2D('',#114,#117);
#119=AXIS2_PLACEMENT_2D('',#115,#2);
#120=AXIS2_PLACEMENT_2D('',#116,#2);
#121=(ANNOTATION_SYMBOL_OCCURRENCE()DIMENSION_CURVE_TERMINATOR(.ORIGIN.)REPRESENTATION_ITEM('T')STYLED_ITEM((#35),#123)TERMINATOR_SYMBOL(#104));
#122=(ANNOTATION_SYMBOL_OCCURRENCE()DIMENSION_CURVE_TERMINATOR(.TARGET.)REPRESENTATION_ITEM('T')STYLED_ITEM((#35),#124)TERMINATOR_SYMBOL(#104));
#123=DEFINED_SYMBOL('',#125,#126);
#124=DEFINED_SYMBOL('',#125,#127);
#125=PRE_DEFINED_TERMINATOR_SYMBOL('filled arrow');
#126=SYMBOL_TARGET('',#118,0.5,0.5);
#127=SYMBOL_TARGET('',#119,0.5,0.5);
#128=DRAUGHTING_CALLOUT_RELATIONSHIP('','primary',#101,#129);
#129=(DRAUGHTING_CALLOUT((#130))DRAUGHTING_ELEMENTS()REPRESENTATION_ITEM($)STRUCTURED_DIMENSION_CALLOUT());
#130=(ANNOTATION_OCCURRENCE()ANNOTATION_TEXT_OCCURRENCE()REPRESENTATION_ITEM('dimension value')STYLED_ITEM((#132),#131));
#131=(DIMENSION_TEXT_ASSOCIATIVITY()MAPPED_ITEM(#137,#129)REPRESENTATION_ITEM('T')TEXT_LITERAL('60 REF',#120,'middleline centre',.RIGHT.,#135)TEXT_LITERAL_WITH_EXTENT(#136));
#132=PRESENTATION_STYLE_ASSIGNMENT((#133));
#133=(TEXT_STYLE('Dim',#134)TEXT_STYLE_WITH_BOX_CHARACTERISTICS((BOX_HEIGHT(3.),BOX_WIDTH(2.))));
#134=TEXT_STYLE_FOR_DEFINED_FONT(#30);
#135=PRE_DEFINED_TEXT_FONT('sans-serif');
#136=PLANAR_EXTENT('',13.,3.);
#137=REPRESENTATION_MAP(#138,#139);
#138=(LENGTH_MEASURE_WITH_UNIT()MEASURE_REPRESENTATION_ITEM()MEASURE_WITH_UNIT(LENGTH_MEASURE(0.),#7)REPRESENTATION_ITEM($));
#139=SHAPE_DIMENSION_REPRESENTATION('',(#138),#9);
#140=DIMENSIONAL_CHARACTERISTIC_REPRESENTATION(#141,#139);
#141=DIMENSIONAL_LOCATION_WITH_PATH($,$,#142,#143,#144);
#142=SHAPE_ASPECT('','',$,.U.);
#143=SHAPE_ASPECT('','',$,.U.);
#144=SHAPE_ASPECT('','',$,.U.);
#145=PROPERTY_DEFINITION('','',#142);
#146=PROPERTY_DEFINITION('','',#143);
#147=PROPERTY_DEFINITION('','',#144);
#148=SHAPE_DEFINITION_REPRESENTATION(#145,#151);
#149=SHAPE_DEFINITION_REPRESENTATION(#146,#152);
#150=SHAPE_DEFINITION_REPRESENTATION(#147,#153);
#151=SHAPE_REPRESENTATION('',(#110),#9);
#152=SHAPE_REPRESENTATION('',(#111),#9);
#153=SHAPE_REPRESENTATION('',(#2),#9);
#154=PLUS_MINUS_TOLERANCE(#155,#141);
#155=TOLERANCE_VALUE(#156,#157);
#156=MEASURE_WITH_UNIT(LENGTH_MEASURE(-0.1),#7);
#157=MEASURE_WITH_UNIT(LENGTH_MEASURE(0.2),#7);
"""

LEADER = """
#101=LEADER_DIRECTED_CALLOUT('Edges',(#102,#103));
#102=LEADER_CURVE('T',(#35),#104);
#103=ANNOTATION_TEXT_OCCURRENCE('note',(#35),#105);
#104=POLYLINE('',(#110,#111,#112));
#105=TEXT_LITERAL_WITH_EXTENT('','A',#113,'middleline centre',.RIGHT.,#115,#116);
#106=LEADER_TERMINATOR('T',(#35),#107,#102);
#107=DEFINED_SYMBOL('',#108,#109);
#108=PRE_DEFINED_TERMINATOR_SYMBOL('open arrow');
#109=SYMBOL_TARGET('',#114,1.,1.);
#110=CARTESIAN_POINT('',(15.,15.));
#111=CARTESIAN_POINT('',(35.,35.));
#112=CARTESIAN_POINT('',(55.,35.));
#113=AXIS2_PLACEMENT_2D('',#117,#2);
#114=AXIS2_PLACEMENT_2D('',#110,#118);
#115=PRE_DEFINED_TEXT_FONT('sans-serif');
#116=PLANAR_EXTENT('',3.,4.);
#117=CARTESIAN_POINT('',(60.,35.));
#118=DIRECTION('',(-1.,-1.));
"""


def lettering(
    text="AB",
    *,
    font="Dotum.ttf",
    height=2.0,
    width=1.5,
    angle=0.0,
    slant=0.0,
    direction="1.,0.",
    path="RIGHT",
    mirror="0.,0.",
    spacing=0.0,
    align="middleline centre",
    attribute="",
    extent=8.0,
):
    """A text style and its independently oriented placement."""
    marker = ";Attribute_text_string" if attribute else ""
    return f"""
#100=TEXT_LITERAL_WITH_EXTENT('{attribute}','{text}',#107,'{align}',.{path}.,#104,#105);
#101=ANNOTATION_TEXT_OCCURRENCE('Edges;T{marker}',(#102),#100);
#102=PRESENTATION_STYLE_ASSIGNMENT((#103));
#103=(TEXT_STYLE('Plain',#109)TEXT_STYLE_WITH_BOX_CHARACTERISTICS((BOX_HEIGHT({height}),BOX_WIDTH({width}),BOX_SLANT_ANGLE({slant}),BOX_ROTATE_ANGLE({angle})))TEXT_STYLE_WITH_MIRROR(#111)TEXT_STYLE_WITH_SPACING(LENGTH_MEASURE({spacing})));
#104=EXTERNALLY_DEFINED_TEXT_FONT(IDENTIFIER('{font}'),#106);
#105=PLANAR_EXTENT('',{extent},{height});
#106=EXTERNAL_SOURCE(IDENTIFIER('local'));
#107=AXIS2_PLACEMENT_2D('',#108,#110);
#108=CARTESIAN_POINT('',(15.,14.));
#109=TEXT_STYLE_FOR_DEFINED_FONT(#33);
#110=DIRECTION('',({direction}));
#111=AXIS2_PLACEMENT_2D('',#1,#112);
#112=DIRECTION('',({mirror}));
"""
