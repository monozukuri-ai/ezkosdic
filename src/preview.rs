use std::io::Cursor;

use image::{
    codecs::{bmp::BmpDecoder, png::PngEncoder},
    ImageDecoder, ImageEncoder,
};

use crate::MAX_PREVIEW_PIXELS;

pub(crate) struct Preview {
    pub size: (u32, u32),
    pub png: Vec<u8>,
}

pub(crate) fn decode(hex_string: &str) -> Result<Preview, String> {
    let dib = hex::decode(hex_string).map_err(|_| "invalid hexadecimal DIB")?;
    let head = bitmap_header(&dib)?;
    // Check dimensions before the decoder builds a palette or a pixel buffer.
    let width = i32::from_le_bytes(head[4..8].try_into().unwrap());
    let height = i32::from_le_bytes(head[8..12].try_into().unwrap());
    if width <= 0
        || height == 0
        || (width as u64) * u64::from(height.unsigned_abs()) > MAX_PREVIEW_PIXELS
    {
        return Err("invalid or excessive DIB dimensions".into());
    }
    let decoder =
        BmpDecoder::new_without_file_header(Cursor::new(&dib)).map_err(|e| e.to_string())?;
    let size = decoder.dimensions();
    if size != (width as u32, height.unsigned_abs())
        || decoder.total_bytes() > MAX_PREVIEW_PIXELS * 4
    {
        return Err("invalid DIB pixel count".into());
    }
    let mut pixels = vec![0; decoder.total_bytes() as usize];
    let color = decoder.color_type();
    decoder.read_image(&mut pixels).map_err(|e| e.to_string())?;
    let mut png = Vec::new();
    PngEncoder::new(&mut png)
        .write_image(&pixels, size.0, size.1, color.into())
        .map_err(|e| e.to_string())?;
    Ok(Preview { size, png })
}

fn bitmap_header(dib: &[u8]) -> Result<&[u8], String> {
    let head = dib.get(..40).ok_or("truncated DIB")?;
    if head[..4] != 40u32.to_le_bytes() || head[12..14] != 1u16.to_le_bytes() {
        return Err("unsupported DIB header".into());
    }
    let bpp = u16::from_le_bytes([head[14], head[15]]);
    let compression = u32::from_le_bytes(head[16..20].try_into().unwrap());
    if !matches!((bpp, compression), (8, 1) | (8, 0) | (24, 0) | (32, 0)) {
        return Err("unsupported DIB pixel format".into());
    }
    let palette = u32::from_le_bytes(head[32..36].try_into().unwrap());
    if palette > 256 {
        return Err("DIB palette too large".into());
    }
    Ok(head)
}
