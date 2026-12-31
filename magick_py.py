#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: magick_py.py, ImageMagick-style image CLI emulation in Python.

PURPOSE & SCOPE
- Implement magick_py.py ("magick-py" 1.0.0), a single-file CLI emulating the classic
  ImageMagick tool family: magick/convert, identify, mogrify, montage, composite, compare.
- Backend priority: OpenCV (cv2) for codecs and filters, scikit-image (skimage) for specialty
  ops (swirl, restoration, metrics, exposure, measure.label), Pillow (PIL) for ImageColor/
  ImageDraw/ImageFont and gif/ico/psd/tga I/O; numpy is the pixel engine. All are hard
  dependencies, imported lazily inside the functions that use them. Module-level imports:
  math, os, re, sys, hashlib, contextlib, and "from __future__ import annotations".
- Shebang #!/data/data/com.termux/files/usr/bin/env python (Termux). Out of scope (never
  implement): animation frames, most -distort methods, -colors/-remap quantization,
  -dispatch/-conjure, video, EXIF, -draw image compositing.
- The module docstring doubles as the help text: main() prints it for bare invocation
  (return 1) and for -help/--help/-h (return 0); the -help option handler prints it too.

FUNCTIONAL REQUIREMENTS
- Dispatch, main(argv=None) (defaults to sys.argv[1:]); guard
  "if __name__ == '__main__': sys.exit(main())":
  - no args -> print(__doc__), return 1.
  - first token "-version"/"--version" -> print "magick-py 1.0.0", return 0.
  - first token "-help"/"--help"/"-h" -> print(__doc__), return 0.
  - first token (lowercased) in COMMANDS {"magick", "convert", "identify", "mogrify",
    "montage", "composite", "compare"} -> run that command with the remaining tokens.
  - otherwise treat the entire argv as a convert command line.
  - MagickError is caught at top level: write "magick-py: <msg>\n" to stderr, return
    ERROR_CODES.get(kind, 2) with ERROR_CODES = {"usage": 1, "badarg": 2, "badimage": 3,
    "notfound": 4}.
- convert/magick "in... [options] out": the LAST token is the output; error "missing output
  file" (usage) when it starts with "-", "(" or ")"; empty argv -> "usage: convert input
  [options] output" (usage). Remaining tokens run through the option engine; if no image
  resulted but -size was set, start from an "xc:white" canvas; still none -> "no input image"
  (usage). Multiple images are appended vertically; write imgs[0] to the output. Return 0.
- identify "[-format FMT] [-verbose] file...": -format (alias "-format:") consumes one
  argument; -verbose and -ping are flags; other dash-tokens skipped silently; no files ->
  "usage: identify file..." (usage). Per file record meta path/filename/size, then:
  -format -> print(format_identify(img, FMT)); -verbose -> print "Image: <path>",
  "  Format: <format>", "  Geometry: <w>x<h>+0+0", "  Depth: 8 bits", "  Colors: <n>", and
  per channel "  Statistics (<Red|Green|Blue|Gray|Alpha>):" plus
  "    min: {:.0f}  max: {:.0f}  mean: {:.3f}  std: {:.3f}"; default ->
  print(f"{path} {format} {w}x{h} {'srgb' if c >= 3 else 'gray'} 8-bit"). Return 0.
- mogrify "[options] file...": separate options from files with a dry-probe pass: for a
  token starting with -/+, look up its handler; when found, run it on a clone of a 1x1x3
  dummy image with an ArgStream over the following tokens, counting consumed tokens n
  (MagickError during the probe still yields n; any other exception yields 0); those n
  tokens join the option list; unknown dash-tokens consume nothing. Each file is read, the
  option list applied, and the result written in place, or to
  os.path.join(state.monopath, basename) when -path set monopath. No files -> usage error.
- composite "[options] overlay base output": -gravity, -compose, -geometry and -watermark
  each consume one argument (other dash-options consume none); need >= 3 file tokens else
  "usage: composite [options] overlay base output" (usage). Build overlay/base images,
  apply -compose via parse_compose (default "Over"), -gravity lowercased, -geometry as
  Geometry, composite, write. Return 0.
- montage "in... [-tile WxH] [-geometry G] [-mode M] [-label S] [-shadow] out": -tile,
  -geometry (alias "-geometry:"), -mode, -label consume one argument; -shadow is a flag;
  other dash-tokens skipped; the last non-option token is the output. Usage error when
  inputs or the output are missing. Read inputs, montage_images, write. Return 0.
- compare "[-metric M] A B [diff]": -metric (alias "-metric:"), -fuzz and -write consume one
  argument (fuzz/write otherwise ignored); other dash-tokens skipped; need >= 2 files.
  Print the metric string; return 0 if the numeric value is exactly 0 else 1. When a third
  file is given, write a diff visualization: resize B to A's size if needed, then
  clamp_u8(abs(a - b) * 10) with a fresh CLIState.

OPTION ENGINE
- ArgStream(argv): next(what="value") raises MagickError(f"missing {what}") on exhaustion;
  peek() -> token or None; rest() -> remaining list.
- apply_options(imgs, argv, state): iterate tokens; a token starting with "-" or "+" is an
  option looked up in OPTION_TABLE under _norm_opt (sign char + lowercased remainder; the
  sign is part of the identity, e.g. -append vs +append). Unknown options are NOT fatal:
  write "magick-py: warning: unknown option <tok> ignored" to stderr and continue. "("
  appends None to the image list (group marker); ")" is a no-op. Any other token is an
  input pushed via load_input: canvas specs xc:/canvas:/gradient:/radial-gradient:/
  solid: (dimensions from -size), "null:" -> 1x1x4 zero image, else read_image with meta
  path/filename/size recorded. The state is stored on the stack_apply function object.
- stack_apply(imgs, fn): apply fn to imgs[-1] ("no image on stack" error when empty).
  Single-shot -region: when state.region and state.pending_region are set, crop to the
  region, apply fn to the sub-image, paste it back into the full image, clear both flags.
- OPTION_TABLE is populated by _reg(name, fn). Registered options (exact spellings):
  - state settings (one argument each unless noted): -size WxH, -quality N, -depth N,
    -compress T, -background C, -bordercolor C, -mattecolor C, -fill C, -stroke C,
    -strokewidth N, -undercolor C, -font NAME, -pointsize N, -gravity G, -compose OP,
    -fuzz V[%], -seed N, -label S, -comment S, -set K V (two args; writes meta on the last
    image), -define K [V] (value only when it does not start with "-"), -write FILE (writes
    the last image immediately), -strip (removes the comment meta).
  - -channel SPEC: r/red, g/green, b/blue, a/alpha/opacity, c/cyan, m/magenta, y/yellow,
    k/black select one channel; rgb/cmy -> {0,1,2}; rgba/all/cmyk -> {0,1,2,3}; gray/grey
    sets channel_gray and {0,1,2}; unknown spec is an error.
  - geometry/resize ops (one argument): -resize G, -scale G (INTER_NEAREST for percent
    scaling, else INTER_AREA), -sample G (strided subsampling), -thumbnail G (resize),
    -crop G, -extent G, -roll G (offsets become dx/dy), -chop G, -shave G, -border G,
    -frame G, -raise G, -region G, -shear XxY, -rotate DEG, -swirl DEG, -wave RxL
    (amplitude, wavelength), -implode A, -spread R, -blur RxS, -gaussian-blur RxS,
    -sharpen RxS, -adaptive-blur RxS, -adaptive-sharpen RxS (alias of -adaptive-blur),
    -unsharp RxS+A+T, -canny RxS, -charcoal RxS, -convolve KERNEL, -emboss [RxS],
    -kuwahara [R=3], -resize-family ops all honor the pending -region.
  - ops with optional argument (consumed only when the next token looks like a geometry:
    starts with a digit and is not an existing file path): -edge [R], -reduce-noise [G],
    -median [G].
  - no-argument ops: -trim, -flip (up), -flop (left), -transpose, -transverse, -despeckle,
    -enhance, -auto-level, -equalize, -normalize, -monochrome, -separate, -clone (append a
    clone of the last image), -swap (swap last two), -reverse, -coalesce, -repager,
    -repage, -ping (all no-ops or trivial), -delete IDX (pops that index when valid),
    -duplicate IDX (appends a clone of the last image), -flatten, -mosaic, -append
    (vertical; an optional "h"/"v" token overrides), +append (horizontal), -append-vertical.
  - value ops: -modulate BxSxH, -colorspace T (alias -grayscale), -level B,W[,G] (a single
    "N%" token means black=0, white=N), -level-colors C1[,C2], -posterize N, -threshold V,
    -black-threshold V, -solarize V, -tint C, -colorize OPACITY [COLOR] (color only when the
    next token does not start with "-"; default "red"), -opaque COLOR (replace matching
    pixels with -fill, or white when fill is transparent), -transparent COLOR (alpha=0 on
    match), -alpha ACTION (on/set/opaque; off/background; transparent; extract/copy; shape;
    anything else is an error), -negate [opacity|alpha|matte], -evaluate OP VAL, -noise
    TYPE (a pure digit means gaussian), -attenuate V (consumed, no effect), -swizzle SPEC,
    -fx EXPR, -morphology METHOD[:ITER] KERNEL, -dither METHOD (2x2 ordered dither),
    -ordered-dither [N] (leading integer, default 2), -annotate TEXT [G] (text first, then
    optional geometry for the x/y origin), -draw STRING (see drawing).
  - ignored-with-argument no-ops: -density, -units, -interpolate, -filter,
    -sampling-factor, -thickness, -stroke-dasharray.
  - -version prints "magick-py 1.0.0 (ImageMagick-style emulation in Python; backends: cv2,
    skimage, PIL)" and exits 0 via sys.exit; -list TYPE prints "magick-py: no -list <what>
    support"; -help prints __doc__.
- -draw STRING: split on ";"; each command is "primitive args...". Setting primitives
  (rotate, translate, scale, gravity, fill, stroke, stroke-width, opacity, font, font-size,
  text-anchor) update state (only fill, stroke, stroke-width, gravity have effect; rotate
  and the rest are accepted no-ops). Drawing primitives use PIL ImageDraw on an RGBA/RGB
  copy with -fill/-stroke (transparent fill/stroke means None) and strokewidth (min 1,
  rounded): line x1,y1 x2,y2; rectangle (4 coords); roundrectangle (5, radius); circle
  (cx,cy,r); ellipse (cx,cy,rx,ry); polygon (point pairs); point x,y; polyline/path (point
  pairs, joint="curve"); arc (box + two angles); text x,y words... (delegates to
  annotate_image); image -> MagickError "use composite". Non-numeric tokens coerce to 0.0.

PUBLIC INTERFACE
- class MagickError(Exception): __init__(self, msg, kind="badarg"); kind defaults to
  "badarg" when not in ERROR_CODES.
- class Geometry(spec): parses "[W][x[H]][%][!<>^@][+-X][+-Y]" (regex fullmatch; at least
  one of W/H/%/offsets required, else MagickError "invalid geometry"). Attributes raw, w,
  h, percent, flags, x, y. resize_size(self, w, h) implements -resize semantics: "@" area
  cap (W is the pixel-area limit, shrink only), "%" scale factor, "x200"/"200" preserve
  aspect, "!" exact, "^" fill (scale max), default fit (scale min), "<" only shrink larger,
  ">" only enlarge smaller; results clamped to >= 1 px with round(). __repr__.
- class Image(arr, meta=None): wraps a uint8 numpy array of shape (h, w, c) with c in
  {1, 3, 4} in RGB(A) channel order ("unsupported channel count" badimage otherwise; non-
  uint8 input clipped and cast; 2D input becomes (h, w, 1)). Properties h, w, c, has_alpha;
  clone(); to_gray() (cv2 BGR2GRAY), to_rgb() (RGBA composites over meta "background",
  default white), to_rgba(), add_alpha(opaque=True), drop_alpha(bg=None), bgr() /
  static from_bgr(bgr, meta=None) (cv2 BGRA boundary conversion). meta is a dict.
- class CLIState: mutable option state with defaults size=None, quality=92, compress=None,
  depth=8, background=white, bordercolor=#dfdfdf, mattecolor=#a0a0a0, fill=black,
  stroke=none, strokewidth=1.0, undercolor=none, font=None, pointsize=12.0,
  gravity="northwest", compose="Over", channels={0,1,2}, channel_gray=False, fuzz=0.0,
  region=None, seed=None, tile="1x", montage_* = None/False, monopath=None, label=None.
  rng() -> np.random.default_rng(seed) (fresh unseeded when seed is None).
- class Stats(arr): min/max/mean/std/median (0.0 for empty), kurtosis (excess, -3) and skew
  (when size > 2 and std > 0), entropy (256-bin histogram, log2), unique, n; __str__ =
  "min=%.4f max=%.4f mean=%.4f std=%.4f".
- Constants: QUANTUM = 255.0; FORM_READ_CV2 (png jpg jpeg jp2 tif tiff bmp ppm pgm pbm webp
  pfm sr ras); FORM_WRITE_CV2 (same minus pfm/sr/ras); FORM_WRITE_PIL (gif ico psd tga);
  ERROR_CODES; _GRAVITY (9 keywords + short forms nw/n/ne/w/c/e/sw/s/se + forget/undefined,
  mapped to (x_index, y_index) on a 0..2 grid); _FONT_PATHS (DejaVuSans, DejaVuSans-Bold,
  LiberationSans-Regular, NotoSansSC-Regular under /usr/share/fonts); _KERNELS; _COMPOSE_
  ALIASES; _FX_TOKEN_RE; _FORMAT_CODES; OPTION_TABLE; COMMANDS.
- Parsing helpers: clamp_u8(arr) (round then clip 0..255); parse_number(tok) -> float;
  parse_value(tok, allow_percent=True) -> (float, is_percent); quantize(v, pct) -> absolute
  0..255 (percent * 255/100); parse_color(tok, alpha=True) -> np.uint8 [r,g,b,a] via
  none/transparent, gray(N%)/grey(...) with half-up rounding, else PIL ImageColor.getrgb
  (unknown -> MagickError); parse_gravity(tok); gravity_xy(grav, box_w, box_h, img_w,
  img_h) -> top-left placement; split_geom(tok) -> (W, H) ints (either may be None);
  parse_radius_sigma(tok) -> (radius, sigma) from "R", "RxS", "0x1+2+0.5"; parse_compose(tok)
  (canonical names: Over In Out Atop Xor Plus Minus Multiply Screen Overlay Darken Lighten
  Hardlight Softlight Difference Exclusion ColorDodge ColorBurn Copy Clear Dst Src Bumpmap
  Blend DivideDst; accepts lower/underscore/hyphen aliases).
- I/O: ext_of(path); read_image(path) (missing -> notfound error; cv2.imread
  IMREAD_UNCHANGED for FORM_READ_CV2, PIL fallback for the rest incl. gif/ico; P/PA/LA
  modes converted to RGBA; meta["format"] = ext.upper(), "JPEG" for jpg); write_image(path,
  img, state=None) (no extension -> error; makedirs; fully-opaque alpha dropped; JPEG
  always loses alpha over the background; gif saved with disposal=2, ico with
  sizes=[(w,h)]; depth 16 scales to uint16 * 257; png compression map {"none": 0, "zip": 9,
  "lzw": 6, "bzip": 6} default 3; jpg/webp use state.quality; cv2.imwrite failure ->
  badimage error); file_size(path) (0 on OSError); create_canvas(spec, state) (solid
  xc:/canvas:/solid:, radial-gradient:C1-C2 with C1 at center, gradient:C1-C2 vertical with
  C1 at top; second color defaults to black; dimensions from state.size or 1x1);
  load_input(tok, state); get_font(size, bold=False) (first existing path from
  _FONT_PATHS, bold order [1::2], regular [::2]+[1::2]; ImageFont.load_default fallback).
- Channel machinery: chan_sel(img, state, include_alpha=None); map_channels(img, func,
  state, keep_alpha=True); region_crop(img, state) ((sub_image, (x, y)) or None; negative
  offsets measured from the far edge); channel_image(img, channel); separate_channel(img,
  state); swizzle_image(img, spec) (R/G/B/A/K/O/C/M/Y mapping; synthesizes alpha when
  needed; at least 2 channels).
- Geometric ops (signatures): resize_image(img, geom, interp=None); crop_image(img, geom,
  state) (background-filled box, gravity centering without offsets, negative offsets from
  the right/bottom edge); extent_image(img, geom, state) (gravity placement, offsets
  override); trim_image(img, state) (autocrop borders within fuzz of the top-left pixel);
  rotate_image(img, degrees, state, expand=True) (positive = clockwise; rad of -degrees);
  shear_image(img, sx, sy, state); roll_image(img, dx, dy); swirl_image(img, degrees)
  (skimage swirl, strength=10, radius=max(w,h)); wave_image(img, amplitude, wavelength,
  state, method='sine') (vertical sine displacement via cv2.remap); implode_image(img,
  amount) (radial remap rn ** (|a| * 2.5)); spread_image(img, radius, rng) (random +-
  radius integer offsets, INTER_NEAREST); append_images(imgs, state, vertical=True)
  (gravity-aligned stacking on background canvas); border_image(img, w, h, color, state);
  frame_image(img, w, h, state) (bevel: light top/left, dark bottom/right, from mattecolor
  +/- tones); raise_image(img, w, h, state, raised=True).
- Color/tonal ops: modulate_image(img, bright=100, sat=100, hue=100) (HSV; IM hue 100% ==
  180 degrees); colorspace_convert(img, target) (gray/grey/grayscale/greyscale, rgb/srgb,
  cmy/cmyk/cmyk:, hsl, hsv, hsi, rec709/709, ohta, lab, xyz, ycbcr, linear-gray; anything
  else, incl. transparent, errors); im_hsi(img); level_image(img, black, white, gamma);
  level_colors(img, black, white, by_percent); auto_level(img, clip=0.0); negate_image(img,
  state, channel_only=False); evaluate_op(img, op, value, state) (add subtract multiply
  divide pow log threshold and or xor lshift rshift; noise-named ops add normal noise of
  sigma max(1, value)).
- Convolution: parse_kernel(tok) (named kernels identity/unity, laplacian[:N] with variants
  0/1/2/3/5/7, sobel[:rotated], prewitt, roberts[:rotated], kirsch, compass, cross,
  diagonal, edge, gaussian/blur (normalized), sharpen[:0], unsharp, box/square/disk/
  diamond/plus/ring[:radius]; explicit "WxH[:origin] v,v,..." with value-count validation;
  bare square number lists); laplacian_kernel(n); shape_kernel(kind, radius) (odd size
  ceil(2r)+1, zero-sum fallback to all-ones); convolve_image(img, kernel, state,
  correlate=False, div=1.0, bias=0.0) (cv2.filter2D per channel, BORDER_CONSTANT, even
  kernels padded to odd, kernel flipped unless correlate, divided by div when given);
  morphology_op(img, kernel, method, state, iterations=1) (dilate, erode, open/opening,
  close/closing, gradient/dilate-erode, tophat/top-hat, blackhat/bottomhat/black-hat,
  smooth/blur, convolve/correlate, edge/edgein/edgeout, median; thresholded kernel as the
  structural element, even sides padded); blur_image(img, radius, sigma) (sigma = radius/2
  when only radius given; kernel size ceil(2*sigma)|1; no-op when both 0); gaussian_blur_
  image (alias); sharpen_image(img, radius, sigma) (2*img - blurred); unsharp_image(img,
  radius, sigma, amount, threshold) (img + (img-blur)*amount, threshold-masked); adaptive_
  blur_image (alias of blur); canny_image (cv2.Canny 50/150); edge_image (Sobel magnitude);
  despeckle_image (median 3x3 twice per channel); enhance_image (bilateral 5/50/50, alpha
  preserved); reduce_noise_image (median 3x3 per channel); emboss_image(img, radius=0.0,
  sigma=0.0) (fixed 3x3 emboss kernel); kuwahara_image(img, radius=3) (skimage
  denoise_tv_chambolle weight=0.05).
- Compositing: alpha_composite_op(base, overlay, op='Over', state=None) -> RGBA uint8
  array implementing all canonical compose ops (Porter-Duff algebra on straight alpha with
  0..255 floats); composite_images(base, overlay, op, state, geometry=None) (geometry
  offsets position the overlay, negative offsets from the far edge, clipped to the base;
  otherwise gravity placement; the overlay is clipped to the base).
- Drawing/annotation: draw_primitive(img, state, primitive, args); annotate_image(img,
  state, text, xy=None) (PIL text with -fill and -pointsize via get_font, top-left origin).
- Threshold/binary: threshold_image(img, value, state, invert=False) (grayscale >= value ->
  white; RGBA keeps alpha); threshold_band(img, low, high, state).
- fx engine: fx_eval(img, expr) -> Image (see ALGORITHMS); _hue_of(img); _sat_of(img).
- Analysis: image_stats(img) (channel names Gray / Red,Green,Blue / +Alpha); unique_colors(
  img) (unique rows of the (h*w, c) matrix); format_identify(img, fmt); histogram_text(img,
  bins=256) (lines "<v:3d>: <hash marks, capped 60> (<n>)" for non-empty bins, or
  "(empty)"); compare_images(a, b, metric='RMSE') -> (value, formatted, None) (metrics
  RMSE/NRMSE /255 with "{:.10f} ({:.6f}%)" formatting, MAE same, MAE64 raw, PSNR (10 *
  log10(255^2/mse), "inf" for identical), MSE /255^2 with percent, AE and FUZZ (nonzero
  diff count), SSIM (skimage structural_similarity on grayscale), PAE and MAX (max abs
  diff); channel mismatch promotes both to RGBA; size mismatch resizes B with "<w>x<h>!").
- Misc ops: equalize_image (skimage equalize_hist per RGB channel, alpha preserved);
  normalize_image (per-channel 2%/98% percentile stretch); posterize_image(img, levels)
  (levels clamped >= 2, round to multiples of 255/(n-1)); ordered_dither_image(img, dim=2)
  (Bayer matrices for dim 2/3/4, binary output; other dims error); add_noise_image(img,
  kind, attenuate, state) (gaussian sigma 20; impulse/salt-pepper: 5% of pixels +/- 255;
  laplacian scale 10; poisson lambda 10; uniform -30..30; random -25..25; attenuate
  multiplies the noise; alpha channel never noised); monochrome_image (4x4 Bayer, >=
  threshold white); charcoal_image(img, radius, sigma) (inverted edges, optionally
  blurred); solarize_image(img, threshold) (invert >= threshold); tint_image; colorize_
  image(img, fill, opacity) (default 35%); opaque_image(img, color); transparent_image(img,
  color, state, invert=False) (fuzz-tolerant match: sum abs diff <= fuzz * channels);
  replace_color(img, old_color, new_color, opaque=False, state=None); floodfill_paint(img,
  target_color, fill_color, x, y, border=None, state=None) (skimage.measure.label connected
  region containing (x, y) within fuzz of the seed color).
- Framework: apply_options(imgs, argv, state); _norm_opt(tok); stack_apply(imgs, fn);
  load_input(tok, state); _looks_geom(tok) (truthy, starts with a digit, not an existing
  path); _flat_coords(args, n) / _pair_coords(args) (comma/space coordinate soup, padded
  with 0.0); apply_draw_setting(prim, val, state); the op_* handler family (one function
  per registered option, signature (imgs, st, state)); _reg(name, fn); cmd_convert(argv),
  cmd_identify(argv), cmd_mogrify(argv), cmd_composite(argv), cmd_montage(argv),
  cmd_compare(argv); montage_images(imgs, state); main(argv=None). A few extra op_*
  helpers exist unregistered (op_caption, op_function, op_evaluate_sequence, op_hald_clut,
  op_preview, op_channel_reset, op_crop_offset, op_flip_flop, op_separate_reset,
  op_channel_set, op_interpolative, op_trim_bench, op_latLon_flat, op_help2,
  op_delete_last, op_morphology_convolve) with equivalent trivial/raising behavior.

ARCHITECTURE & ALGORITHMS
- Pixel pipeline: everything operates on the Image wrapper's uint8 RGB(A) numpy array;
  cv2 expects BGR so Image.bgr()/from_bgr convert at the boundary. Float math is done in
  0..255 space with clamp_u8 (np.round, i.e. round-half-to-even, then clip) at the end;
  percentages use QUANTUM = 255.0.
- fx_eval: normalize p{x,y} and p[x,y] to p(x,y); tokenize with _FX_TOKEN_RE (numbers,
  identifiers with optional -segments, single-char operators + - * / % ^ ( ) < > = ! : , .
  & | ?); recursive-descent parse with precedence ?: < | < & < == != < <= >= < > < + - <
  * / % < ^ < unary - + ! < postfix. Operators are truthy at > 0.5; division/modulo by
  ~0 yields 0; comparisons return 0.0/1.0 arrays. Symbols: u/s/v/t (gray channel),
  w/h, i/j (x/y index grids), T/N/M = 0, maxima/minima/mean/std-dev (gray stats),
  intensity, hue, saturation, lightness/luma/luminance, e, pi, phi, QuantumRange = 1.0;
  channel suffix .r/.g/.b/.a/.gray/.c/.m/.y/.k on image symbols (missing channels read as
  0, alpha defaults to 1 on gray images); p(x,y) samples the gray channel with clipping.
  Functions: abs ceil floor round sqrt sin cos tan atan exp log ln min max hypot atan2
  sign rand gaussian lerp intensity (rand/gaussian use np.random.default_rng(0)). The
  result is broadcast to (h, w), clipped to 0..1, scaled by 255; output keeps alpha for
  RGBA, single channel for gray, else replicated to 3 channels.
- identify -format expansion (_FORMAT_CODES, longest-match first, backslash escapes, "%"
  then unknown code emits the literal character): notable codes %m format, %w/%h (and
  %W/%H) dimensions, %z "8", %e/%f filename, %i path, %b size, %k/%K unique colors,
  %c/%C comment, %x/%y "72.0", %q/%Q channels*8, %g "WxH", %G "WxH+0+0", %n "1", %@
  w*h, %% literal percent, and %[...] long forms: colors, width, height, channels
  (gray/srgb/srgba), depth "8", opaque (bool), entropy, mean, standard-deviation, max,
  min, signature (sha256 of arr.tobytes, first 32 hex chars), type (Grayscale/
  TrueColor/TrueColorAlpha), version "magick-py 1.0"; the remaining single-letter codes
  return fixed defaults (empty string, "0", "Undefined", "." etc.).
- montage_images: -tile "WxH" gives columns and rows (rows <= 0 -> ceil(n / cols), cols
  clamped >= 1); -geometry gives cell size and padding from the offsets; tiles are resized
  to fit (cell minus 2*pad when both set, else width-only), RGBA-converted, centered in
  their cells on a background-filled canvas; -shadow draws a (0,0,0,90) offset copy.
- mogrify's dry probe and convert's stack semantics share one engine; unknown options warn
  to stderr instead of failing (a deliberate, forgiving subset of IM).

EDGE CASES & ERROR HANDLING
- Missing files -> MagickError kind "notfound" (exit 4); unreadable/unsupported images ->
  "badimage" (exit 3); malformed arguments (geometry, color, kernel, value, fx syntax) ->
  "badarg" (exit 2); wrong command usage -> "usage" (exit 1).
- Writing requires a file extension ("output needs an extension"); parent directories are
  created; write failures raise badimage.
- Empty stacks, empty appends, oversized -shave (2*h >= img.h or 2*w >= img.w) and
  unknown channel/compose/colorspace/morphology/noise/evaluate specs are explicit errors.
- Fully-opaque alpha is dropped on save; JPEG always composites over -background.
- The pending -region applies to exactly one following image operation, then resets.

NON-FUNCTIONAL
- Whole-image vectorized numpy processing (no streaming); memory O(w*h*c) per image.
- Deterministic output except noise/spread (controlled by -seed via state.rng(); fx
  randomness uses a fixed seed 0). No temp files, no config, no network. Portability:
  Linux + Termux shebang; font discovery falls back to PIL's default bitmap font."""

from __future__ import annotations
import math
import os
import re
import sys


QUANTUM = 255.0  # 8-bit quantum range used for all percentage math

FORM_READ_CV2 = {"png", "jpg", "jpeg", "jp2", "tif", "tiff", "bmp", "ppm", "pgm", "pbm", "webp", "pfm", "sr", "ras"}
FORM_WRITE_CV2 = {"png", "jpg", "jpeg", "jp2", "tif", "tiff", "bmp", "ppm", "pgm", "pbm", "webp"}
FORM_WRITE_PIL = {"gif", "ico", "psd", "tga"}

ERROR_CODES = {"usage": 1, "badarg": 2, "badimage": 3, "notfound": 4}


class MagickError(Exception):
    def __init__(self, msg, kind="badarg"):
        super().__init__(msg)
        self.kind = kind if kind in ERROR_CODES else "badarg"


# ---------------------------------------------------------------- utilities


def clamp_u8(arr):
    """Clip to 0..255 with rounding (IM rounds to nearest quantum)."""
    import numpy as np

    a = np.asarray(arr, dtype=float)
    return np.clip(np.round(a), 0, QUANTUM).astype(np.uint8)


def parse_number(tok):
    """Parse a plain number token (no %)."""
    try:
        return float(tok)
    except (TypeError, ValueError):
        msg = f"expected a number, got {tok!r}"
        raise MagickError(msg)


def parse_value(tok, allow_percent=True):
    """Parse '80', '80%', '0.5' -> (value, is_percent)."""
    tok = str(tok).strip()
    pct = tok.endswith("%")
    if pct:
        tok = tok[:-1]
    try:
        v = float(tok)
    except ValueError:
        msg = f"expected a value, got {tok!r}"
        raise MagickError(msg)
    if pct and not allow_percent:
        msg = f"percent not allowed here: {tok}%"
        raise MagickError(msg)
    return v, pct


def quantize(v, pct):
    """value+percent-flag -> absolute 0..255 scale value."""
    return v * QUANTUM / 100.0 if pct else v


def parse_color(tok, alpha=True):
    """Parse an ImageMagick color: named, #hex, rgb(), rgba(), hsl(),
    gray(N%), 'none'/'transparent'.  Returns np.uint8 array [r,g,b,a]."""
    import numpy as np
    from PIL import (
        Image as PILImage,
        ImageColor,
        ImageDraw,
        ImageFont,
    )

    s = str(tok).strip()
    low = s.lower()
    if low in ("none", "transparent"):
        return np.zeros(4, np.uint8)
    if low == "transparent[0]":  # rarely used spelling
        return np.zeros(4, np.uint8)
    m = re.fullmatch(r"(?:gray|grey)\(\s*([0-9.]+)(%?)\s*\)", low)
    if m:
        if m.group(2):
            v = float(m.group(1)) * QUANTUM / 100.0
        else:
            v = float(m.group(1))
        v = min(max(v, 0), QUANTUM)
        g = math.floor(v + 0.5)  # IM rounds half up
        return np.array([g, g, g, 255], np.uint8)
    try:
        got = ImageColor.getrgb(s)
    except Exception:
        msg = f"unknown color {tok!r}"
        raise MagickError(msg)
    if len(got) == 4 and not alpha:
        got = got[:3]
    out = np.zeros(4, np.uint8)
    out[: len(got)] = np.asarray(got[:4], np.uint8)
    out[len(got) :] = 255
    return out


_GRAVITY = {
    "northwest": (0, 0),
    "north": (1, 0),
    "northeast": (2, 0),
    "west": (0, 1),
    "center": (1, 1),
    "east": (2, 1),
    "southwest": (0, 2),
    "south": (1, 2),
    "southeast": (2, 2),
    "nw": (0, 0),
    "n": (1, 0),
    "ne": (2, 0),
    "w": (0, 1),
    "c": (1, 1),
    "e": (2, 1),
    "sw": (0, 2),
    "s": (1, 2),
    "se": (2, 2),
    "forget": (1, 1),
    "undefined": (1, 1),
}


def parse_gravity(tok):
    g = str(tok).strip().lower()
    if g not in _GRAVITY:
        msg = f"unknown gravity {tok!r}"
        raise MagickError(msg)
    return g if g in ("forget", "undefined") else g


def gravity_xy(grav, box_w, box_h, img_w, img_h):
    """Top-left placement of img inside box for a gravity keyword."""
    g = _GRAVITY.get(str(grav).lower(), (1, 1))
    cx = (box_w - img_w) // 2 if box_w >= img_w else (box_w - img_w) // 2
    cy = (box_h - img_h) // 2 if box_h >= img_h else (box_h - img_h) // 2
    x = (0, max(cx, 0), max(box_w - img_w, 0))[g[0]]
    y = (0, max(cy, 0), max(box_h - img_h, 0))[g[1]]
    return x, y


class Geometry:
    """ImageMagick geometry: WxH{%^!<>@}{+-}X{+-}Y.

    Flags (applied by resize_size()):
      none  fit inside box, aspect preserved
      !     ignore aspect ratio
      ^     fill the box (result may exceed it)
      <     only shrink larger images
      >     only enlarge smaller images
      @     limit total pixel area
    """

    def __init__(self, spec):
        self.raw = spec = str(spec).strip()
        m = re.fullmatch(
            r"(?:(\d+(?:\.\d+)?)?(?:x(\d+(?:\.\d+)?)?)?)?" r"(%?)([!<>^@]*)((?:[+-]\d+)?)(?:([+-]\d+))?", spec
        )
        if not m or (
            m.group(1) is None and m.group(2) is None and not m.group(3) and m.group(5) is None and m.group(6) is None
        ):
            msg = f"invalid geometry {spec!r}"
            raise MagickError(msg)
        self.w = float(m.group(1)) if m.group(1) else None
        self.h = float(m.group(2)) if m.group(2) else None
        self.percent = bool(m.group(3))
        self.flags = m.group(4) or ""
        self.x = int(m.group(5)) if m.group(5) else 0
        self.y = int(m.group(6)) if m.group(6) else 0

    def resize_size(self, w, h):
        """Compute output (w, h) for -resize semantics."""
        if "@" in self.flags:  # area limit takes precedence: cap pixels
            area = self.w  # '@' binds to W, e.g. '10000@'
            cur = w * h
            if cur > area:
                s = math.sqrt(area / cur)
                return max(1, round(w * s)), max(1, round(h * s))
            return w, h
        if self.percent:  # '50%' scales both axes by the same factor
            f = (self.w or 100.0) / 100.0
            return max(1, round(w * f)), max(1, round(h * f))
        bw, bh = self.w, self.h
        if bw is None and bh is None:
            return w, h
        if bw is None and bh is not None:  # 'x200'
            bw = w * (bh / h) if h else bh
        if bh is None and bw is not None:  # '200'
            bh = h * (bw / w) if w else bw
        if "!" in self.flags:
            out_w, out_h = bw, bh
        elif "^" in self.flags:
            s = max(bw / w, bh / h) if w and h else 1.0
            out_w, out_h = w * s, h * s
        else:
            s = min(bw / w, bh / h) if w and h else 1.0
            out_w, out_h = w * s, h * s
        out_w, out_h = max(1.0, out_w), max(1.0, out_h)
        if "<" in self.flags and w * h <= out_w * out_h:
            return w, h
        if ">" in self.flags and w * h >= out_w * out_h:
            return w, h
        return max(1, round(out_w)), max(1, round(out_h))

    def __repr__(self):
        return f"Geometry({self.raw!r})"


# ------------------------------------------------------------ Image wrapper


class Image:
    """Array container.  arr shape (h, w, c): c=1 gray, 3 RGB, 4 RGBA.
    Channel order is RGB (cv2 calls convert at the boundary)."""

    def __init__(self, arr, meta=None):
        import numpy as np

        arr = np.asarray(arr)
        if arr.ndim == 2:
            arr = arr[:, :, None]
        if arr.ndim != 3 or arr.shape[2] not in (1, 3, 4):
            msg = "unsupported channel count"
            raise MagickError(msg, "badimage")
        if arr.dtype != np.uint8:
            arr = np.clip(arr.astype(float), 0, 255).astype(np.uint8)
        self.arr = np.ascontiguousarray(arr)
        self.meta = dict(meta or {})

    # -- properties ----------------------------------------------------
    @property
    def h(self):
        return self.arr.shape[0]

    @property
    def w(self):
        return self.arr.shape[1]

    @property
    def c(self):
        return self.arr.shape[2]

    @property
    def has_alpha(self):
        return self.c == 4

    def clone(self):
        return Image(self.arr.copy(), self.meta.copy())

    def __repr__(self):
        return f"Image({self.w}x{self.h}x{self.c})"

    # -- channel-format conversions -------------------------------------
    def to_gray(self):
        import cv2

        if self.c == 1:
            return self
        rgb = self.to_rgb().arr[..., ::-1]  # BGR for cv2
        g = cv2.cvtColor(rgb, cv2.COLOR_BGR2GRAY)
        return Image(g[:, :, None], self.meta)

    def to_rgb(self):
        import numpy as np

        if self.c == 3:
            return self
        if self.c == 1:
            return Image(np.repeat(self.arr, 3, axis=2), self.meta)
        # RGBA -> RGB: composite over the stored background color
        bg = self.meta.get("background", np.array([255, 255, 255], np.uint8))
        a = self.arr[..., 3:4].astype(float) / 255.0
        rgb = self.arr[..., :3].astype(float) * a + np.asarray(bg, float) * (1 - a)
        return Image(rgb.astype(np.uint8), self.meta)

    def to_rgba(self):
        import numpy as np

        if self.c == 4:
            return self
        if self.c == 1:
            rgb = np.repeat(self.arr, 3, axis=2)
        else:
            rgb = self.arr
        a = np.full(rgb.shape[:2] + (1,), 255, np.uint8)
        return Image(np.dstack([rgb, a]), self.meta)

    def add_alpha(self, opaque=True):
        import numpy as np

        if self.c == 4:
            return self
        rgb = np.repeat(self.arr, 3, axis=2) if self.c == 1 else self.arr
        a = np.full(rgb.shape[:2] + (1,), 255 if opaque else 0, np.uint8)
        return Image(np.dstack([rgb, a]), self.meta)

    def drop_alpha(self, bg=None):
        import numpy as np

        if self.c != 4:
            return self
        meta = dict(self.meta)
        if bg is not None:
            meta["background"] = np.asarray(bg, np.uint8)[:3]
        im = self.to_rgb()
        im.meta = meta
        return im

    # -- cv2 boundaries --------------------------------------------------
    def bgr(self):
        """Array in cv2 order: BGR / BGRA (for cvtColor etc.)."""
        if self.c == 3:
            return self.arr[..., ::-1]
        if self.c == 4:
            return self.arr[..., [2, 1, 0, 3]]
        return self.arr

    @staticmethod
    def from_bgr(bgr, meta=None):
        import numpy as np

        bgr = np.asarray(bgr)
        if bgr.ndim == 2:
            return Image(bgr[:, :, None], meta)
        if bgr.shape[2] == 3:
            return Image(bgr[..., ::-1], meta)
        if bgr.shape[2] == 4:
            return Image(bgr[..., [2, 1, 0, 3]], meta)
        msg = "bad cv2 array"
        raise MagickError(msg, "badimage")


def _pad_stack(imgs, bg=(255, 255, 255, 255)):
    """Stack images on canvas sized to max dims, alpha-aware, top-left."""
    import numpy as np

    h = max(i.h for i in imgs)
    w = max(i.w for i in imgs)
    bg = np.asarray(bg, np.uint8)
    out = []
    for im in imgs:
        im = im.to_rgba()
        canvas = np.empty((h, w, 4), np.uint8)
        canvas[:] = bg
        canvas[: im.h, : im.w] = im.arr
        out.append(Image(canvas, im.meta))
    return out


# ------------------------------------------------------------------- fonts

_FONT_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/chinese/NotoSansSC-Regular.ttf",
]


def get_font(size, bold=False):
    from PIL import (
        Image as PILImage,
        ImageColor,
        ImageDraw,
        ImageFont,
    )

    paths = _FONT_PATHS[1::2] if bold else _FONT_PATHS[::2] + _FONT_PATHS[1::2]
    for p in paths:
        if os.path.exists(p):
            return ImageFont.truetype(p, int(size))
    return ImageFont.load_default()


# ----------------------------------------------------------------- file IO


def ext_of(path):
    return os.path.splitext(str(path))[1].lower().lstrip(".")


def read_image(path):
    """Read any supported file -> Image. cv2 first, PIL for the rest."""
    import cv2
    import numpy as np
    from PIL import (
        Image as PILImage,
        ImageColor,
        ImageDraw,
        ImageFont,
    )

    if not os.path.isfile(path):
        msg = f"no such file: {path}"
        raise MagickError(msg, "notfound")
    ext = ext_of(path)
    img = None
    if ext in FORM_READ_CV2:
        raw = cv2.imread(path, cv2.IMREAD_UNCHANGED)
        if raw is not None:
            if raw.ndim == 2:
                img = Image(raw[:, :, None])
            elif raw.shape[2] == 1:
                img = Image(raw[:, :, 0][:, :, None])
            else:
                img = Image.from_bgr(raw)
    if img is None:  # PIL branch (gif, ico, pcd, anything cv2 missed)
        pil = PILImage.open(path)
        pil.seek(0) if getattr(pil, "n_frames", 1) > 1 else None
        if pil.mode in ("P", "PA"):
            pil = pil.convert("RGBA")
        elif pil.mode == "LA":
            pil = pil.convert("RGBA")
        arr = np.asarray(pil.convert("RGBA" if "A" in pil.mode else ("L" if pil.mode == "L" else "RGB")))
        if arr.ndim == 2:
            arr = arr[:, :, None]
        img = Image(arr)
    img.meta["format"] = PILImage.open(path).format if ext in ("", None) else ext.upper()
    if ext == "jpg":
        img.meta["format"] = "JPEG"
    return img


def write_image(path, img, state=None):
    """Write Image to path. cv2 for the usual formats, PIL for gif/ico."""
    import cv2
    import numpy as np
    from PIL import (
        Image as PILImage,
        ImageColor,
        ImageDraw,
        ImageFont,
    )

    state = state or CLIState()
    ext = ext_of(path)
    if not ext:
        msg = f"output needs an extension: {path}"
        raise MagickError(msg)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    # like IM: drop a fully-opaque alpha channel on save (RGB file)
    if img.c == 4 and (img.arr[..., 3] == 255).all():
        img = img.drop_alpha(state.background)
    if ext in {"jpg", "jpeg"}:
        img = img.drop_alpha(state.background if state else None)
    if ext in FORM_WRITE_PIL:
        pil = PILImage.fromarray(img.arr.squeeze() if img.c == 1 else img.arr)
        params = {}
        if ext == "gif":
            params["disposal"] = 2
        if ext == "ico":
            params["sizes"] = [(img.w, img.h)]
        pil.save(path, **params)
        return path
    arr = img.arr
    if img.c == 3:
        arr = arr[..., ::-1]  # RGB -> BGR for cv2
    elif img.c == 4:
        arr = arr[..., [2, 1, 0, 3]]  # RGBA -> BGRA
    if state.depth == 16:
        arr = arr.astype(np.uint16) * 257
    params = []
    if ext == "png":
        comp = {"none": 0, "zip": 9, "lzw": 6, "bzip": 6}.get((state.compress or "").lower(), 3)
        params += [cv2.IMWRITE_PNG_COMPRESSION, int(comp)]
    if ext in ("jpg", "jpeg"):
        params += [cv2.IMWRITE_JPEG_QUALITY, int(state.quality)]
        arr = img.drop_alpha(state.background).arr
    if ext == "webp":
        params += [cv2.IMWRITE_WEBP_QUALITY, int(state.quality)]
    cv2.imwrite(path, arr, params)
    if not os.path.isfile(path):
        msg = f"failed to write {path}"
        raise MagickError(msg, "badimage")
    return path


def file_size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


# -------------------------------------------------------------- canvas creation


def create_canvas(spec, state):
    """xc:COLOR, canvas:COLOR, gradient:C1-C2, radial-gradient:C1-C2,
    solid:COLOR, tile ignored. Uses -size (state) for dimensions."""
    import numpy as np

    w, h = state.size or (1, 1)
    spec = spec.strip()
    if spec.startswith(("xc:", "canvas:", "solid:")):
        color = parse_color(spec.split(":", 1)[1] or "white")
        arr = np.zeros((h, w, 4), np.uint8)
        arr[:] = color
        return Image(arr)
    if spec.startswith("radial-gradient:"):
        parts = spec.split(":", 1)[1].split("-", 1)
        c0 = parse_color(parts[0])
        c1 = parse_color(parts[1] if len(parts) > 1 else "black")
        yy, xx = np.mgrid[0:h, 0:w]
        cx, cy = (w - 1) / 2.0, (h - 1) / 2.0
        r = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
        r = r / (r.max() or 1.0)
        arr = c1[None, None] + (c0 - c1)[None, None] * (1 - r)[:, :, None]
        return Image(arr.astype(np.uint8))
    if spec.startswith("gradient:"):
        parts = spec.split(":", 1)[1].split("-", 1)
        c0 = parse_color(parts[0])
        c1 = parse_color(parts[1] if len(parts) > 1 else "black")
        top = np.tile(c0[None, None, :], (1, w, 1))
        bot = np.tile(c1[None, None, :], (1, w, 1))
        arr = np.concatenate([np.repeat(top, h, 0), np.repeat(bot, h, 0)], 0)
        arr = arr.astype(float)
        # vertical linear interpolation
        t = np.linspace(0, 1, h)[:, None, None]
        arr = c0[None, None] * (1 - t) + c1[None, None] * t
        full = np.repeat(arr, 1, axis=1)
        out = np.empty((h, w, 4), np.uint8)
        out[:] = np.clip(full, 0, 255)
        return Image(out)
    msg = f"unknown canvas spec {spec!r}"
    raise MagickError(msg)


# ------------------------------------------------------------------ state


class CLIState:
    """Mutable option state shared by all option handlers."""

    def __init__(self):
        self.size = None  # -size WxH (for xc:/gradient:)
        self.quality = 92  # -quality (jpeg/webp)
        self.compress = None  # -compress
        self.depth = 8  # -depth
        self.background = parse_color("white")
        self.bordercolor = parse_color("#dfdfdf")
        self.mattecolor = parse_color("#a0a0a0")  # bevel mid tone
        self.fill = parse_color("black")
        self.stroke = parse_color("none")
        self.strokewidth = 1.0
        self.undercolor = parse_color("none")
        self.font = None
        self.pointsize = 12.0
        self.gravity = "northwest"
        self.compose = "Over"
        self.channels = {0, 1, 2}  # RGB; alpha = 3
        self.channel_gray = False  # -channel Gray: ops act on luminance
        self.fuzz = 0.0  # absolute 0..255 tolerance
        self.region = None  # (x, y, w, h) from -region
        self.seed = None  # -seed for noise/spread
        self.tile = "1x"  # montage
        self.montage_geometry = None
        self.montage_mode = None
        self.montage_shadow = False
        self.montage_frame = None
        self.montage_label = None
        self.monopath = None  # mogrify -path
        self.label = None

    def rng(self):
        import numpy as np

        if self.seed is None:
            return np.random.default_rng()
        return np.random.default_rng(self.seed)


def chan_sel(img, state, include_alpha=None):
    """Indices of active channels for this image shape."""
    sel = [c for c in state.channels if c < img.c]
    if include_alpha is True and img.c > 3:
        sel = list(range(img.c))
    return sel or list(range(min(img.c, 3)))


def map_channels(img, func, state, keep_alpha=True):
    """Apply func to selected channels in place-style; func: (h,w)->(h,w)."""
    out = img.arr.copy()
    for c in chan_sel(img, state):
        ch = out[:, :, c] if out.ndim == 3 else out
        out[:, :, c] = func(ch)
    return Image(out, img.meta)


def region_crop(img, state):
    """Return (sub_image, paste_pos) for the active -region, or None."""
    if not state.region:
        return None
    x, y, w, h = state.region
    x = int(x if x >= 0 else max(0, img.w + x))
    y = int(y if y >= 0 else max(0, img.h + y))
    w = int(min(w if w > 0 else img.w, img.w - x))
    h = int(min(h if h > 0 else img.h, img.h - y))
    if w <= 0 or h <= 0:
        return None
    return Image(img.arr[y : y + h, x : x + w].copy(), img.meta), (x, y)


def _interp_flag(shrink):
    import cv2

    return cv2.INTER_AREA if shrink else cv2.INTER_LINEAR


def resize_image(img, geom, interp=None):
    """Resize by Geometry spec using cv2.resize."""
    import cv2

    w, h = geom.resize_size(img.w, img.h)
    if (w, h) == (img.w, img.h):
        return img
    shrink = w < img.w and h < img.h
    interp = _interp_flag(shrink) if interp is None else interp
    arr = cv2.resize(img.arr, (w, h), interpolation=interp)
    return Image(arr, img.meta)


def crop_image(img, geom, state):
    """IM -crop semantics: box WxH, offsets honored with gravity."""
    import numpy as np

    w, h = geom.w, geom.h
    if geom.percent:  # crop by percent of image size
        f = (w or 100.0) / 100.0
        w, h = img.w * f, img.h * f
    if w is None:
        w = img.w
    if h is None:
        h = img.h
    w, h = int(w), int(h)
    off_x, off_y = geom.x, geom.y
    if off_x < 0:
        off_x = img.w + off_x - w  # IM: -X measures from right edge
    if off_y < 0:
        off_y = img.h + off_y - h
    if off_x == 0 and off_y == 0 and ("^" not in geom.flags and not geom.percent):
        # no offset: gravity centered crop box
        gx, gy = gravity_xy(state.gravity if state else "center", img.w, img.h, w, h)
        off_x, off_y = gx, gy
    sub = np.zeros((max(h, 1), max(w, 1), img.c), np.uint8)
    bg = state.background if state else parse_color("white")
    sub[:] = bg[: img.c]
    x0, y0 = max(0, off_x), max(0, off_y)
    x1, y1 = min(img.w, off_x + w), min(img.h, off_y + h)
    if x1 > x0 and y1 > y0:
        sub[
            y0 - max(0, off_y) : y0 - max(0, off_y) + (y1 - y0), x0 - max(0, off_x) : x0 - max(0, off_x) + (x1 - x0)
        ] = img.arr[y0:y1, x0:x1]
    return Image(sub, img.meta)


def extent_image(img, geom, state):
    """Pad/cut canvas to WxH keeping gravity placement, background fill."""
    import numpy as np

    w = int(geom.w or img.w)
    h = int(geom.h or img.h)
    if geom.percent:
        f = (geom.w or 100.0) / 100.0
        w, h = max(1, int(img.w * f)), max(1, int(img.h * f))
    bg = state.background
    canvas = np.empty((h, w, img.c), np.uint8)
    canvas[:] = bg[: img.c] if img.c == 4 else bg[:3]
    x, y = gravity_xy(state.gravity, w, h, img.w, img.h)
    if geom.x or geom.y:  # explicit offsets override gravity
        x, y = geom.x, geom.y
    x, y = max(0, x), max(0, y)
    hh, ww = min(h - y, img.h), min(w - x, img.w)
    if hh > 0 and ww > 0:
        canvas[y : y + hh, x : x + ww] = img.arr[:hh, :ww]
    return Image(canvas, img.meta)


def trim_image(img, state):
    """Autocrop: remove borders equal (within fuzz) to the corner color."""
    import numpy as np

    g = img.to_gray().arr[..., 0].astype(int)
    ref = int(g[0, 0])
    diff = np.abs(g - ref) > state.fuzz
    if not diff.any():
        return img
    ys, xs = np.where(diff)
    y0, y1 = ys.min(), ys.max() + 1
    x0, x1 = xs.min(), xs.max() + 1
    return Image(img.arr[y0:y1, x0:x1].copy(), img.meta)


def rotate_image(img, degrees, state, expand=True):
    """Rotate by degrees CCW-positive? IM: positive = clockwise.
    IM -rotate follows 'positive rotates clockwise (math negative)'."""
    import cv2
    import numpy as np

    rad = math.radians(-float(degrees))
    h, w = img.h, img.w
    if expand:
        c, s = abs(math.cos(rad)), abs(math.sin(rad))
        nw, nh = round(h * s + w * c), round(h * c + w * s)
    else:
        nw, nh = w, h
    M = cv2.getRotationMatrix2D(((w - 1) / 2.0, (h - 1) / 2.0), -math.degrees(rad), 1.0)
    M[0, 2] += (nw - w) / 2.0
    M[1, 2] += (nh - h) / 2.0
    bg = state.background if state else parse_color("white")
    canvas = np.empty((nh, nw, img.c), np.uint8)
    canvas[:] = bg[: img.c]
    if img.c == 1:
        rot = cv2.warpAffine(img.arr, M, (nw, nh), flags=cv2.INTER_LINEAR)
        return Image(rot[:, :, None], img.meta)
    rot = cv2.warpAffine(img.arr, M, (nw, nh), flags=cv2.INTER_LINEAR)
    return Image(rot, img.meta)


def shear_image(img, sx, sy, state):
    """-shear XdegxYdeg (skew); IM positive shear direction is screen-y."""
    import cv2
    import numpy as np

    sx, sy = float(sx), float(sy)
    h, w = img.h, img.w
    ox = abs(math.tan(math.radians(sx))) * h
    oy = abs(math.tan(math.radians(sy))) * w
    nw, nh = round(w + ox), round(h + oy)
    M = np.float32([[1, math.tan(math.radians(sx)), 0], [0, 1, 0]])
    # full shear composed with translation into the enlarged canvas
    M = np.float32([[1, math.tan(math.radians(sy)), 0], [math.tan(math.radians(sx)), 1, 0]])
    M[0, 2] = (nw - w) / 2.0
    M[1, 2] = (nh - h) / 2.0
    bg = state.background
    out = cv2.warpAffine(img.arr, M, (nw, nh), flags=cv2.INTER_LINEAR)
    return Image(out, img.meta)


def roll_image(img, dx, dy):
    import numpy as np

    return Image(np.roll(np.roll(img.arr, int(dx), axis=1), int(dy), axis=0), img.meta)


def swirl_image(img, degrees):
    from skimage.transform import swirl as sk_swirl

    out = sk_swirl(img.arr.astype(float) / 255.0, rotation=float(degrees), strength=10, radius=max(img.w, img.h))
    return Image(clamp_u8(out * 255.0), img.meta)


def wave_image(img, amplitude, wavelength, state, method="sine"):
    """Vertical sine displacement of amplitude A over wavelength L."""
    import cv2
    import numpy as np

    A, L = float(amplitude), max(1.0, float(wavelength))
    h, w = img.h, img.w
    yy, xx = np.mgrid[0:h, 0:w]
    shift = A * np.sin(2 * np.pi * xx / L)
    src_x = xx.astype(np.float32)
    src_y = (yy - shift).clip(0, h - 1).astype(np.float32)
    out = cv2.remap(img.arr, src_x, src_y, cv2.INTER_LINEAR)
    return Image(out, img.meta)


def implode_image(img, amount):
    """IM -implode: positive pulls pixels toward center."""
    import cv2
    import numpy as np

    a = float(amount)
    h, w = img.h, img.w
    cy, cx = (h - 1) / 2.0, (w - 1) / 2.0
    yy, xx = np.mgrid[0:h, 0:w]
    dx, dy = xx - cx, yy - cy
    r = np.sqrt(dx * dx + dy * dy)
    rmax = np.hypot(cx, cy)
    rn = (r / rmax).clip(0, 1)
    f = np.power(rn, a * 2.5) if a >= 0 else np.power(rn, -a * 2.5)
    scale = f / (rn + 1e-9)
    src_x = (cx + dx * scale).clip(0, w - 1).astype(np.float32)
    src_y = (cy + dy * scale).clip(0, h - 1).astype(np.float32)
    out = cv2.remap(img.arr, src_x, src_y, cv2.INTER_LINEAR)
    return Image(out, img.meta)


def spread_image(img, radius, rng):
    import cv2
    import numpy as np

    r = int(max(0, float(radius)))
    if r == 0:
        return img
    h, w = img.h, img.w
    dx = rng.integers(-r, r + 1, size=(h, w))
    dy = rng.integers(-r, r + 1, size=(h, w))
    yy, xx = np.mgrid[0:h, 0:w]
    src_x = (xx + dx).clip(0, w - 1).astype(np.float32)
    src_y = (yy + dy).clip(0, h - 1).astype(np.float32)
    out = cv2.remap(img.arr, src_x, src_y, cv2.INTER_NEAREST)
    return Image(out, img.meta)


def append_images(imgs, state, vertical=True):
    """-append / +append: stack images vertically or horizontally."""
    import numpy as np

    if not imgs:
        msg = "nothing to append"
        raise MagickError(msg)
    W = max(i.w for i in imgs) if vertical else sum(i.w for i in imgs)
    H = sum(i.h for i in imgs) if vertical else max(i.h for i in imgs)
    out = np.empty((H, W, 4), np.uint8)
    out[:] = state.background
    y = x = 0
    for im in imgs:
        im = im.to_rgba()
        if vertical:
            gx = gravity_xy(state.gravity, W, 0, im.w, im.h)[0]
            out[y : y + im.h, gx : gx + im.w] = im.arr
            y += im.h
        else:
            gy = gravity_xy(state.gravity, 0, H, im.w, im.h)[1]
            out[gy : gy + im.h, x : x + im.w] = im.arr
            x += im.w
    return Image(out)


def border_image(img, w, h, color, state):
    import numpy as np

    out = np.empty((img.h + 2 * h, img.w + 2 * w, img.c), np.uint8)
    out[:] = color[: img.c]
    out[h : h + img.h, w : w + img.w] = img.arr
    return Image(out, img.meta)


def frame_image(img, w, h, state):
    """-frame WxH+I: 3D bevel frame using matte/border colors."""
    import numpy as np

    hi = state.mattecolor[:3].astype(int)
    light = np.array([min(255, hi[0] + 40), min(255, hi[1] + 40), min(255, hi[2] + 40), 255], np.uint8)[: img.c]
    dark = np.array([max(0, hi[0] - 60), max(0, hi[1] - 60), max(0, hi[2] - 60), 255], np.uint8)[: img.c]
    H, W = img.h + 2 * h, img.w + 2 * w
    out = np.empty((H, W, img.c), np.uint8)
    out[:] = state.bordercolor[: img.c]
    for i in range(int(max(w, h))):
        lcol = light.reshape((1,) * 2 + (img.c,))  # broadcastable
        dcol = dark.reshape((1,) * 2 + (img.c,))
        out[i : H - i, i : i + 1] = light  # left edge light
        out[i : H - i, W - i - 1 : W - i] = dark  # right dark
        out[i : i + 1, i : W - i] = light  # top light
        out[H - i - 1 : H - i, i : W - i] = dark  # bottom dark
    out[h : h + img.h, w : w + img.w] = img.arr
    return Image(out, img.meta)


def raise_image(img, w, h, state, raised=True):
    """-raise WxH: simple light/dark edge bevel without border fill."""
    import numpy as np

    H, W = img.h + 2 * h, img.w + 2 * w
    out = np.empty((H, W, img.c), np.uint8)
    out[:] = state.background[: img.c]
    light = np.array([255, 255, 255, 255], np.uint8)[: img.c]
    dark = np.array([0, 0, 0, 255], np.uint8)[: img.c]
    if not raised:
        light, dark = dark, light
    out[:h, :] = light
    out[:, :w] = np.where(True, light, light)
    out[:, w : W - w][:, :] = out[:, w : W - w]
    out[H - h :, :] = dark
    out[:, W - w :] = dark
    out[h : h + img.h, w : w + img.w] = img.arr
    # top/left light, bottom/right dark (bevel)
    out[:h, :] = light
    out[:, :w] = light
    out[H - h :, :] = dark
    out[:, W - w :] = dark
    return Image(out, img.meta)


# ------------------------------------------------------------- color ops


def modulate_image(img, bright=100, sat=100, hue=100):
    """IM -modulate BxSxH (percent, hue in degrees scale /100)."""
    import cv2
    import numpy as np

    b = float(bright) / 100.0
    s = float(sat) / 100.0
    hdeg = float(hue) / 100.0 * 180.0  # IM: 100% == 180 degrees
    hsv = cv2.cvtColor(img.to_rgb().bgr(), cv2.COLOR_BGR2HSV)
    hsv = hsv.astype(np.float32)
    hsv[..., 0] = (hsv[..., 0] + hdeg * 255.0 / 180.0) % 255.0  # rotate hue
    hsv[..., 1] = np.clip(hsv[..., 1] * s, 0, 255)
    hsv[..., 2] = np.clip(hsv[..., 2] * b, 0, 255)
    rgb = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)
    out = Image.from_bgr(rgb, img.meta)
    if img.c == 4:
        return Image(np.dstack([out.arr, img.arr[..., 3:4]]), img.meta)
    if img.c == 1:
        return out.to_gray()
    return out


def colorspace_convert(img, target):
    """-colorspace Gray / RGB / sRGB / Rec709 / CMY(K) / HSL / HSV etc."""
    import cv2
    import numpy as np

    t = str(target).strip().lower()
    if t in ("gray", "grey", "grayscale", "greyscale"):
        g = img.to_gray()
        if img.c == 4:  # gray + alpha: expand gray to RGB, keep alpha
            return Image(np.dstack([np.repeat(g.arr, 3, axis=2), img.arr[..., 3:4]]), img.meta)
        return g
    if t in ("rgb", "srgb"):
        out = img.to_rgb()
        if img.c == 4:
            return Image(np.dstack([out.arr, img.arr[..., 3:4]]), img.meta)
        return out
    if t in ("cmy", "cmyk", "cmyk:"):
        rgb = img.to_rgb().arr.astype(float) / 255.0
        cmy = 1.0 - rgb
        if t == "cmyk":
            k = cmy.min(axis=2, keepdims=True)
            cmy = cmy / np.where(k > 0, k, 1.0)
            cmy = np.concatenate([cmy, k], axis=2)
        return Image(clamp_u8(cmy * 255.0), img.meta)
    if t == "hsl":
        hls = cv2.cvtColor(img.to_rgb().bgr(), cv2.COLOR_BGR2HLS)
        return Image.from_bgr(hls, img.meta)
    if t == "hsv":
        hsv = cv2.cvtColor(img.to_rgb().bgr(), cv2.COLOR_BGR2HSV)
        return Image.from_bgr(hsv, img.meta)
    if t == "hsi":
        return im_hsi(img)
    if t in ("rec709", "709"):
        g = img.to_rgb().bgr()
        out = cv2.cvtColor(g, cv2.COLOR_BGR2YCR_CB)
        return Image.from_bgr(out, img.meta)
    if t == "ohta":
        r, gch, b = (img.to_rgb().arr[..., i].astype(float) for i in range(3))
        l = (r + gch + b) / 3.0
        a1 = (r + gch - 2 * b) / np.sqrt(6)
        a2 = (r - gch) * np.sqrt(2) / np.sqrt(3)
        arr = np.dstack([l, a1, a2])
        return Image(clamp_u8(arr), img.meta)
    if t == "lab":
        lab = cv2.cvtColor(img.to_rgb().bgr(), cv2.COLOR_BGR2Lab)
        return Image.from_bgr(lab, img.meta)
    if t == "xyz":
        xyz = cv2.cvtColor(img.to_rgb().bgr(), cv2.COLOR_BGR2XYZ)
        return Image.from_bgr(lab := xyz, img.meta)
    if t == "ycbcr":
        ycb = cv2.cvtColor(img.to_rgb().bgr(), cv2.COLOR_BGR2YCrCb)
        return Image.from_bgr(ycb, img.meta)
    if t == "linear-gray":
        g = img.to_rgb().arr.astype(float)
        lin = (g / 255.0) ** 2.2 * 255.0
        return Image(clamp_u8(lin.mean(axis=2)), img.meta)
    if t == "transparent":
        msg = "use -alpha transparent for whole-image alpha"
        raise MagickError(msg)
    msg = f"unsupported colorspace {target!r}"
    raise MagickError(msg)


def im_hsi(img):
    import numpy as np

    rgb = img.to_rgb().arr.astype(float) / 255.0
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    i = (r + g + b) / 3.0
    chroma_min = np.minimum(np.minimum(r, g), b)
    s = np.where(i > 0, 1.0 - chroma_min / (i + 1e-12), 0.0)
    num = 0.5 * ((r - g) + (r - b))
    den = np.sqrt((r - g) ** 2 + (r - b) * (g - b)) + 1e-12
    theta = np.degrees(np.arccos(np.clip(num / den, -1, 1)))
    h = np.where(b <= g, theta, 360.0 - theta)
    arr = np.dstack([h / 360.0 * 255.0, s * 255.0, i * 255.0])
    return Image(clamp_u8(arr), img.meta)


def level_image(img, black, white, gamma):
    """-level B,W[,gamma]: scale range [black, white] to [0, quantum]."""
    import numpy as np

    arr = img.arr.astype(np.float32)
    if img.c == 1:
        arr = arr[..., 0]
    black, white = float(black), float(white)
    rng_ = max(white - black, 1e-6)
    out = ((arr - black) / rng_ * QUANTUM).clip(0, QUANTUM)
    if gamma and float(gamma) != 1.0:
        out = np.power(out / QUANTUM, 1.0 / float(gamma)) * QUANTUM
    if img.c == 1:
        out = np.clip(out, 0, 255).astype(np.uint8)[:, :, None]
    else:
        out = np.clip(out, 0, 255).astype(np.uint8)
    return Image(out, img.meta)


def level_colors(img, black, white, by_percent):
    """-level-colors black[,white]: remap given colors to min/max."""
    import numpy as np

    rgb = img.to_rgb().arr.astype(float)
    bk = np.asarray(black[:3], float)
    out = rgb
    if white is not None:
        wt = np.asarray(white[:3], float)
        rng_ = np.maximum(wt - bk, 1.0)
        out = (rgb - bk) / rng_ * 255.0
    else:
        out = rgb - bk
    return Image(clamp_u8(out), img.meta)


def auto_level(img, clip=0.0):
    """-level 0%,x,1 or auto-level stretch per channel."""
    arr = img.arr.astype(float)
    out = arr.copy()
    for c in range(min(img.c, 3)):
        ch = arr[..., c]
        lo, hi = ch.min(), ch.max()
        if hi > lo:
            out[..., c] = (ch - lo) / (hi - lo) * 255.0
    return Image(clamp_u8(out), img.meta)


def negate_image(img, state, channel_only=False):
    """-negate [opacity]: flip selected channels (or alpha only)."""
    arr = img.arr.copy()
    chs = [3] if channel_only else chan_sel(img, state)
    if 3 in chs and img.c != 4:
        chs = [c for c in chs if c != 3]
    for c in chs:
        if c < img.c:
            arr[..., c] = 255 - arr[..., c]
    return Image(arr, img.meta)


def evaluate_op(img, op, value, state):
    """-evaluate <op> <value> on selected channels."""
    import numpy as np

    op = op.lower()
    arr = img.arr.astype(np.float32)
    v = float(value)
    fn = {
        "add": lambda x: x + v,
        "and": lambda x: np.bitwise_and(x.astype(np.int32), int(v)),
        "divide": lambda x: x / max(v, 1e-6),
        "lshift": lambda x: x.astype(np.int32) << int(v),
        "multiply": lambda x: x * v,
        "or": lambda x: np.bitwise_or(x.astype(np.int32), int(v)),
        "rshift": lambda x: x.astype(np.int32) >> int(v),
        "subtract": lambda x: x - v,
        "xor": lambda x: np.bitwise_xor(x.astype(np.int32), int(v)),
        "pow": lambda x: np.power(x.astype(np.float32), v),
        "log": lambda x: np.log(x + 1) / np.log(v + 1) * 255.0,
        "threshold": lambda x: (x >= v) * 255.0,
        "gaussiannoise": lambda x: x,
        "impulse-noise": lambda x: x,
        "laplacian-noise": lambda x: x,
        "noise": lambda x: x,
    }.get(op)
    if fn is None:
        msg = f"unsupported evaluate op {op!r}"
        raise MagickError(msg)
    out = arr
    if op in ("add", "subtract", "multiply", "divide", "pow", "log", "threshold"):
        out = fn(arr)
        for noise_op in ("gaussiannoise", "noise", "impulse-noise", "laplacian-noise"):
            pass
    if op in ("and", "or", "xor", "lshift", "rshift"):
        for c in chan_sel(img, state):
            out[..., c] = fn(arr[..., c])
    else:
        for c in chan_sel(img, state):
            out[..., c] = fn(arr[..., c])
    if op.endswith("noise"):
        rng_ = state.rng()
        out = arr + rng_.normal(0, max(1.0, v), arr.shape)
    return Image(clamp_u8(out), img.meta)


# ------------------------------------------------------------ convolution

_KERNELS = {
    "blur": ("3x3", 1, 1 / 9, True),
    "gaussian": ("3x3", 1, 1 / 9, True),
    "emboss": ("3x3", 1, -2, True),
    "sharpen": ("3x3", 1, 0, True),
    "sobel": ("3x3", 1, 1, False),
    "roberts": ("2x2", 1, 1, False),
    "prewitt": ("3x3", 1, 1, False),
    "laplacian": ("3x3", 1, 0, True),
    "lo_g": ("5x5", 1, 0, True),
    "log": ("5x5", 1, 0, True),
    "kirsch": ("3x3", 1, 1, False),
    "compass": ("3x3", 1, 1, False),
}


def parse_kernel(tok):
    """Parse a -convolve / -morphology kernel spec string into an array.

    Accepts: comma/space separated numbers with a leading "WxH[:origin]"
    (e.g. '3x3:1,1,1,...'), plain number lists, and named kernels
    ('Laplacian', 'Sobel', 'Gaussian', 'Blur', 'Sharpen', 'Roberts',
    'Prewitt', 'Kirsch', 'Compass', 'Box[:n]', 'Disk[:r]', 'Diamond[:r]',
    'Plus[:r]', 'Square[:r]', 'Cross', 'Diagonal', 'Edge', 'Laplacian:n').
    """
    import numpy as np

    s = str(tok).strip()
    low = s.lower()
    # named kernels -------------------------------------------------------
    if low in {"identity", "unity"}:
        k = np.zeros((3, 3))
        k[1, 1] = 1
        return k
    if low in {"laplacian", "laplacian:0"}:
        return np.array([[0.0, 1.0, 0.0], [1.0, -4.0, 1.0], [0.0, 1.0, 0.0]])
    if re.fullmatch(r"laplacian:\d+", low):
        n = int(low.split(":")[1])
        # -4, -8, -9, ... variants: center = -(neighbors)
        return laplacian_kernel(n)
    if low == "sobel":
        return np.array([[-1.0, 0.0, 1.0], [-2.0, 0.0, 2.0], [-1.0, 0.0, 1.0]])
    if low == "sobel:rotated":
        return np.array([[-1.0, -2.0, -1.0], [0.0, 0.0, 0.0], [1.0, 2.0, 1.0]])
    if low == "prewitt":
        return np.array([[-1.0, 0.0, 1.0], [-1.0, 0.0, 1.0], [-1.0, 0.0, 1.0]])
    if low == "roberts":
        return np.array([[1.0, 0.0], [0.0, -1.0]])
    if low == "roberts:rotated":
        return np.array([[0.0, 1.0], [-1.0, 0.0]])
    if low == "kirsch":
        return np.array([[5.0, -3.0, -3.0], [5.0, 0.0, -3.0], [5.0, -3.0, -3.0]])
    if low == "compass":
        return np.array([[1.0, 1.0, -1.0], [1.0, -2.0, -1.0], [1.0, 1.0, -1.0]])
    if low == "cross":
        k = np.zeros((3, 3), float)
        k[1, :] = 1
        k[:, 1] = 1
        return k
    if low == "diagonal":
        return np.eye(3) * 1.0
    if low == "edge":
        return np.array([[1.0, 1.0, 1.0], [1.0, -8.0, 1.0], [1.0, 1.0, 1.0]])
    if low in ("gaussian", "blur"):
        k = np.array([[1.0, 2.0, 1.0], [2.0, 4.0, 2.0], [1.0, 2.0, 1.0]])
        return k / k.sum()
    if low == "sharpen":
        return np.array([[0.0, -1.0, 0.0], [-1.0, 5.0, -1.0], [0.0, -1.0, 0.0]])
    if low == "sharpen:0":
        return np.array([[0.0, -1.0, 0.0], [-1.0, 5.0, -1.0], [0.0, -1.0, 0.0]])
    if low == "unsharp":
        return np.array([[1.0, 4.0, 1.0], [4.0, -20.0, 4.0], [1.0, 4.0, 1.0]]) / -8.0
    m = re.fullmatch(r"(box|square|disk|diamond|plus|ring)(?::([\d.]+))?", low)
    if m:
        r = float(m.group(2) or 1)
        return shape_kernel(m.group(1), r)
    # explicit matrix ------------------------------------------------------
    m = re.fullmatch(r"(\d+)(?:x(\d+))?(?::(\d+))?(?:x(\d+))?" r"[:\s,;]+(.+)", s)
    if m and m.group(5):
        W = int(m.group(1))
        H = int(m.group(2) or W)
        # '3,3:...' style: two dims then colon then values
        body = m.group(5)
        if ":" in s:
            # split off any 'WxH:' prefix entirely, values after last ':'
            body = s.split(":")[-1]
        nums = [float(v) for v in re.split(r"[,\s;]+", body.strip()) if v != ""]
        if len(nums) != W * H:
            msg = f"kernel expects {W * H} values, got {len(nums)}"
            raise MagickError(msg)
        return np.asarray(nums, float).reshape(H, W)
    # bare number list
    nums = [float(v) for v in re.split(r"[,\s;]+", s) if v != ""]
    if len(nums) >= 2 and all(
        re.fullmatch(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", v) for v in re.split(r"[,\s;]+", s) if v != ""
    ):
        n = len(nums)
        side = round(math.sqrt(n))
        if side * side == n:
            return np.asarray(nums, float).reshape(side, side)
        msg = f"kernel of {n} values is not square"
        raise MagickError(msg)
    msg = f"unrecognized kernel {tok!r}"
    raise MagickError(msg)


def laplacian_kernel(n):
    import numpy as np

    base = {
        0: np.array([[0.0, 1.0, 0.0], [1.0, -4.0, 1.0], [0.0, 1.0, 0.0]]),
        1: np.array([[1.0, 1.0, 1.0], [1.0, -8.0, 1.0], [1.0, 1.0, 1.0]]),
        2: np.array([[1.0, 1.0, 1.0], [1.0, -8.0, 1.0], [1.0, 1.0, 1.0]]),
        3: np.array([[-2.0, 1.0, -2.0], [1.0, -4.0, 1.0], [-2.0, 1.0, -2.0]]),
        5: np.array([[-4.0, -1.0, -4.0], [-1.0, 20.0, -1.0], [-4.0, -1.0, -4.0]]),
        7: np.array([[-1.0, 2.0, -1.0], [2.0, -4.0, 2.0], [-1.0, 2.0, -1.0]]),
    }
    return base.get(n, np.array([[1.0, 1.0, 1.0], [1.0, -8.0, 1.0], [1.0, 1.0, 1.0]]))


def shape_kernel(kind, radius):
    import numpy as np

    r = max(0.5, float(radius))
    n = math.ceil(r * 2) + 1
    yy, xx = np.mgrid[0:n, 0:n]
    c = (n - 1) / 2.0
    d = np.sqrt((xx - c) ** 2 + (yy - c) ** 2)
    if kind in {"box", "square"}:
        k = np.ones((n, n), float)
    elif kind == "disk":
        k = (d <= r).astype(float)
    elif kind == "diamond":
        k = (np.abs(xx - c) + np.abs(yy - c) <= r).astype(float)
    elif kind == "plus":
        k = ((np.abs(xx - c) <= 0.5) | (np.abs(yy - c) <= 0.5)).astype(float)
    elif kind == "ring":
        k = ((d <= r) & (d >= r - 1)).astype(float)
    else:
        msg = f"unknown shape kernel {kind!r}"
        raise MagickError(msg)
    if k.sum() == 0:
        k[:] = 1
    return k


def convolve_image(img, kernel, state, correlate=False, div=1.0, bias=0.0):
    """-convolve / -morphology convolve: 2D correlation on each channel."""
    import cv2
    import numpy as np

    k = np.asarray(kernel, np.float32)
    if k.ndim != 2 or k.size == 0:
        msg = "kernel must be 2D"
        raise MagickError(msg)
    kh, kw = k.shape
    if kh % 2 == 0 or kw % 2 == 0:  # cv2 needs odd sizes: pad to odd
        pad_y = kh % 2 == 0
        pad_x = kw % 2 == 0
        k = np.pad(k, ((0, pad_y), (0, pad_x)), mode="constant")
    if not correlate:
        k = k[::-1, ::-1].copy()
    d = float(div) if div else max(abs(k.sum()), 1e-6) * 0 + 1.0
    arr = img.arr.astype(np.float32)
    out = np.empty_like(arr)
    for c in range(img.c):
        res = cv2.filter2D(arr[..., c], -1, k, borderType=cv2.BORDER_CONSTANT, delta=float(bias))
        out[..., c] = res
    norm = 1.0
    if div and abs(div) > 1e-9:
        norm = float(div)
    out = out / norm
    return Image(clamp_u8(out), img.meta)


def morphology_op(img, kernel, method, state, iterations=1):
    """-morphology <method>[:iter] kernel: dilate/erode/open/close/..."""
    import cv2
    import numpy as np

    m = str(method).lower().split(":")[0]
    it = int(iterations or 1)
    k = np.asarray(kernel, np.float32)
    if k.max() <= 0:
        msg = "empty kernel"
        raise MagickError(msg)
    bin = k > 0.5  # cv2 structural element: 1 = inside
    h, w = bin.shape
    if h % 2 == 0:
        bin = np.pad(bin, ((0, 1), (0, 0)))
    if w % 2 == 0:
        bin = np.pad(bin, ((0, 0), (0, 1)))
    el = bin.astype(np.uint8)
    arr = img.arr.astype(np.float32)
    ch = arr[..., 0] if img.c == 1 else None
    sel = chan_sel(img, state)
    outs = []
    for c in range(img.c):
        ch = arr[..., c]
        if m in ("dilate", "dilate:"):
            r = cv2.dilate(ch, el, iterations=it)
        elif m in ("erode", "erode:"):
            r = cv2.erode(ch, el, iterations=it)
        elif m in {"open", "opening"}:
            r = cv2.morphologyEx(ch, cv2.MORPH_OPEN, el, iterations=it)
        elif m in {"close", "closing"}:
            r = cv2.morphologyEx(ch, cv2.MORPH_CLOSE, el, iterations=it)
        elif m in {"gradient", "dilate-erode"}:
            r = cv2.morphologyEx(ch, cv2.MORPH_GRADIENT, el)
        elif m in {"tophat", "top-hat"}:
            r = cv2.morphologyEx(ch, cv2.MORPH_TOPHAT, el)
        elif m in {"blackhat", "bottomhat", "black-hat"}:
            r = cv2.morphologyEx(ch, cv2.MORPH_BLACKHAT, el)
        elif m in {"smooth", "blur"}:
            r = cv2.blur(ch, (el.shape and el.astype(float) / el.sum()) or 1)
        elif m in {"convolve", "correlate"}:
            r = cv2.filter2D(ch, -1, k.astype(np.float32) / 1.0)
        elif m in {"edge", "edgein", "edgeout"}:
            base = cv2.dilate(ch, el) if m == "edgeout" else cv2.erode(ch, el)
            r = cv2.morphologyEx(ch, cv2.MORPH_GRADIENT, el)
        elif m == "median":
            r = cv2.medianBlur(ch, 3)
        else:
            msg = f"unsupported morphology method {method!r}"
            raise MagickError(msg)
        outs.append(r)
    out = np.stack(outs, axis=-1) if len(outs) > 1 else outs[0][:, :, None]
    return Image(clamp_u8(out), img.meta)


def blur_image(img, radius, sigma):
    """-blur {radius}x{sigma}: gaussian (sigma dominates in IM)."""
    import cv2
    import numpy as np

    r = float(radius or 0)
    s = float(sigma or 0)
    if s <= 0 and r > 0:
        s = r / 2.0  # IM derives sigma from radius
    if s <= 0:
        return img
    k = math.ceil(2 * s) | 1
    arr = img.arr.astype(np.float32)
    out = cv2.GaussianBlur(arr, (k, k), sigmaX=s, sigmaY=s)
    return Image(clamp_u8(out), img.meta)


def gaussian_blur_image(img, radius, sigma):
    return blur_image(img, radius, sigma)


def sharpen_image(img, radius, sigma):
    """-sharpen RxS: unsharp-style sharpen with gaussian blur."""
    import numpy as np

    blurred = blur_image(img, radius, sigma)
    arr = img.arr.astype(np.float32) * 2.0 - blurred.arr.astype(np.float32)
    return Image(clamp_u8(arr), img.meta)


def unsharp_image(img, radius, sigma, amount, threshold):
    """-unsharp RxSxA+T."""
    import numpy as np

    blur = blur_image(img, radius, sigma).arr.astype(np.float32)
    arr = img.arr.astype(np.float32)
    out = arr + (arr - blur) * float(amount)
    if float(threshold) > 0:
        diff = np.abs(arr - blur)
        out = np.where(diff > float(threshold), out, arr)
    return Image(clamp_u8(out), img.meta)


def adaptive_blur_image(img, radius, sigma):
    return blur_image(img, radius, sigma)


def canny_image(img, radius, sigma):
    import cv2

    edges = cv2.Canny(img.to_gray().arr[..., 0], 50, 150)
    return Image(edges[:, :, None], img.meta)


def edge_image(img):
    """-edge: Sobel magnitude on grayscale."""
    import cv2
    import numpy as np

    g = img.to_gray().arr[..., 0].astype(np.float32)
    kx = np.array([[-1, 0, 1], [-2, 0, 2], [-1, 0, 1]], np.float32)
    ky = kx.T
    gx = cv2.filter2D(g, -1, kx)
    gy = cv2.filter2D(g, -1, ky)
    mag = np.hypot(gx, gy)
    return Image(clamp_u8(mag)[:, :, None], img.meta)


def despeckle_image(img):
    """-despeckle: median filter x2 (IM uses tree of medians)."""
    import cv2

    out = img.arr.copy()
    for _ in range(2):
        for c in range(img.c):
            out[..., c] = cv2.medianBlur(out[..., c], 3)
    return Image(out, img.meta)


def enhance_image(img):
    """-enhance: noise reduction (bilateral-lite)."""
    import cv2
    import numpy as np

    arr = img.arr
    out = cv2.bilateralFilter(arr if img.c in (1, 3) else arr[..., :3], 5, 50, 50)
    if img.c == 4:
        out = np.dstack([out, arr[..., 3]])
    return Image(clamp_u8(out), img.meta)


def reduce_noise_image(img, state):
    """-reduce-noise / -median: median filter."""
    import cv2

    arr = img.arr
    out = arr.copy()
    for c in range(img.c):
        out[..., c] = cv2.medianBlur(arr[..., c], 3)
    return Image(out, img.meta)


def emboss_image(img, radius=0.0, sigma=0.0):
    import cv2
    import numpy as np

    k = np.array([[-2.0, -1.0, 0.0], [-1.0, 1.0, 1.0], [0.0, 1.0, 2.0]], np.float32)
    arr = img.arr.astype(np.float32)
    out = np.empty_like(arr)
    for c in range(img.c):
        out[..., c] = cv2.filter2D(arr[..., c], -1, k)
    return Image(clamp_u8(out), img.meta)


def kuwahara_image(img, radius=3):
    """-kuwahara radius: texture-preserving denoise, skimage-based."""

    from skimage.restoration import denoise_tv_chambolle

    arr = img.to_rgb().arr.astype(float) / 255.0
    out = denoise_tv_chambolle(arr, weight=0.05)
    return Image(clamp_u8(out * 255.0), img.meta)


# --------------------------------------------------------------- compositing


def alpha_composite_op(base, overlay, op="Over", state=None):
    """Return RGBA array of overlay applied to base at same size."""
    import numpy as np

    b = base.to_rgba().arr.astype(np.float32)
    o = overlay.to_rgba().arr.astype(np.float32)
    ba = b[..., 3:4] / 255.0
    oa = o[..., 3:4] / 255.0
    out = o.copy()
    if op == "Over":
        na = oa + ba * (1 - oa)
        with np.errstate(divide="ignore", invalid="ignore"):
            out[..., :3] = np.where(na > 0, (o[..., :3] * oa + b[..., :3] * ba * (1 - oa)) / na, 0.0)
        out[..., 3:4] = na * 255.0
    elif op == "In":
        out[..., :3] = o[..., :3]
        out[..., 3:4] = (oa * ba) * 255.0
    elif op == "Out":
        out[..., :3] = o[..., :3]
        out[..., 3:4] = (oa * (1 - ba)) * 255.0
    elif op == "Atop":
        na = ba
        out[..., :3] = o[..., :3] * oa + b[..., :3] * (1 - oa)
        out[..., 3:4] = na * 255.0
    elif op == "Xor":
        na = oa * (1 - ba) + ba * (1 - oa)
        out[..., :3] = np.zeros_like(o[..., :3])
        out[..., 3:4] = na * 255.0
    elif op == "Plus":
        out = np.clip(o + b, 0, 255)
    elif op == "Minus":
        out[..., :3] = np.clip(o[..., :3] - b[..., :3], 0, 255)
        out[..., 3:4] = np.clip(oa * 255 - ba * 255, 0, 255)
    elif op == "Multiply":
        out[..., :3] = o[..., :3] * b[..., :3] / 255.0
        out[..., 3:4] = np.minimum(oa, ba) * 255
    elif op == "Screen":
        out[..., :3] = 255 - (255 - o[..., :3]) * (255 - b[..., :3]) / 255.0
        out[..., 3:4] = np.minimum(oa, ba) * 255
    elif op == "Overlay":
        w = b[..., :3] / 255.0
        out[..., :3] = np.where(
            w < 0.5, 2 * o[..., :3] * b[..., :3] / 255.0, 255 - 2 * (255 - o[..., :3]) * (255 - b[..., :3]) / 255.0
        )
        out[..., 3:4] = np.minimum(oa, ba) * 255
    elif op == "Darken":
        out[..., :3] = np.minimum(o[..., :3], b[..., :3])
        out[..., 3:4] = np.minimum(oa, ba) * 255
    elif op == "Lighten":
        out[..., :3] = np.maximum(o[..., :3], b[..., :3])
        out[..., 3:4] = np.minimum(oa, ba) * 255
    elif op == "Hardlight":
        ov = o[..., :3] / 255.0
        out[..., :3] = np.where(
            ov < 0.5, 2 * o[..., :3] * b[..., :3] / 255.0, 255 - 2 * (255 - o[..., :3]) * (255 - b[..., :3]) / 255.0
        )
        out[..., 3:4] = np.minimum(oa, ba) * 255
    elif op == "Softlight":
        ov = o[..., :3] / 255.0
        bnv = b[..., :3] / 255.0
        out[..., :3] = ((1 - 2 * ov) * bnv**2 + 2 * ov * bnv) * 255.0
        out[..., 3:4] = np.minimum(oa, ba) * 255
    elif op == "Difference":
        out[..., :3] = np.abs(o[..., :3] - b[..., :3])
        out[..., 3:4] = np.minimum(oa, ba) * 255
    elif op == "Exclusion":
        out[..., :3] = o[..., :3] + b[..., :3] - 2 * o[..., :3] * b[..., :3] / 255.0
        out[..., 3:4] = np.minimum(oa, ba) * 255
    elif op == "ColorDodge":
        w = np.where(b[..., :3] >= 255, 255, np.minimum(255, o[..., :3] * 255.0 / np.maximum(255 - b[..., :3], 1)))
        out[..., :3] = w
        out[..., 3:4] = np.minimum(oa, ba) * 255
    elif op == "ColorBurn":
        w = np.where(b[..., :3] <= 0, 0, np.maximum(0, 255 - (255 - o[..., :3]) * 255.0 / np.maximum(b[..., :3], 1)))
        out[..., :3] = w
        out[..., 3:4] = np.minimum(oa, ba) * 255
    elif op == "Copy":
        out = o.copy()
    elif op == "Clear":
        out = np.zeros_like(o)
    elif op == "Dst":
        out = b.copy()
    elif op == "Src":
        out = o.copy()
    elif op == "Bumpmap":
        na = oa * ba
        out[..., :3] = o[..., :3] * ba
        out[..., 3:4] = na * 255.0
    elif op == "Blend":
        out[..., :3] = o[..., :3] / 2.0 + b[..., :3] / 2.0
        out[..., 3:4] = np.minimum(oa, ba) * 255
    elif op == "DivideDst":
        with np.errstate(divide="ignore", invalid="ignore"):
            w = np.where(b[..., :3] > 0, np.minimum(255, o[..., :3] * 255.0 / b[..., :3]), 255)
        out[..., :3] = w
        out[..., 3:4] = np.minimum(oa, ba) * 255
    else:
        msg = f"unsupported compose method {op!r}"
        raise MagickError(msg)
    return clamp_u8(out)


_COMPOSE_ALIASES = {
    "over": "Over",
    "in": "In",
    "out": "Out",
    "atop": "Atop",
    "xor": "Xor",
    "plus": "Plus",
    "minus": "Minus",
    "multiply": "Multiply",
    "screen": "Screen",
    "overlay": "Overlay",
    "darken": "Darken",
    "lighten": "Lighten",
    "hardlight": "Hardlight",
    "hard-light": "Hardlight",
    "softlight": "Softlight",
    "soft-light": "Softlight",
    "difference": "Difference",
    "divide": "DivideDst",
    "divide-dst": "DivideDst",
    "divide_dst": "DivideDst",
    "exclusion": "Exclusion",
    "colordodge": "ColorDodge",
    "color-dodge": "ColorDodge",
    "colorburn": "ColorBurn",
    "color-burn": "ColorBurn",
    "copy": "Copy",
    "clear": "Clear",
    "dst": "Dst",
    "src": "Src",
    "bumpmap": "Bumpmap",
    "blend": "Blend",
}


def parse_compose(tok):
    s = str(tok).strip().replace("_", "-")
    key = s.lower()
    if key in _COMPOSE_ALIASES:
        return _COMPOSE_ALIASES[key]
    if key.title() in _COMPOSE_ALIASES.values():
        return key.title()
    msg = f"unknown compose method {tok!r}"
    raise MagickError(msg)


def composite_images(base, overlay, op, state, geometry=None):
    """Overlay onto base with gravity/geometry offsets, compose op."""
    op = parse_compose(op) if op else "Over"
    if geometry:
        gx, gy = geometry.x, geometry.y
        if geometry.x or geometry.y:
            pass
    W, H = base.w, base.h
    canvas = base.to_rgba().arr.copy()
    if geometry and (geometry.x or geometry.y):
        x, y = int(geometry.x), int(geometry.y)
        x = max(0, min(x, W - overlay.w)) if x >= 0 else max(0, W + x)
        y = max(0, min(y, H - overlay.h)) if y >= 0 else max(0, H + y)
        ov = overlay.to_rgba().arr
        region = canvas[y : y + ov.shape[0], x : x + ov.shape[1]]
        if region.shape[:2] == ov.shape[:2]:
            tmp = Image(region)
            comp = alpha_composite_op(tmp, Image(ov), op, state)
            canvas[y : y + ov.shape[0], x : x + ov.shape[1]] = comp
        return Image(canvas, base.meta)
    # gravity placement
    gx, gy = gravity_xy(state.gravity, W, H, overlay.w, overlay.h)
    ov = overlay.to_rgba().arr
    y0, y1 = gy, min(gy + ov.shape[0], H)
    x0, x1 = gx, min(gx + ov.shape[1], W)
    sub = canvas[y0:y1, x0:x1]
    sub_ov = ov[: y1 - y0, : x1 - x0]
    if sub.shape[:2] == sub_ov.shape[:2] and sub.size:
        tmp = Image(sub)
        comp = alpha_composite_op(tmp, Image(sub_ov), op, state)
        canvas[y0:y1, x0:x1] = comp
    return Image(canvas, base.meta)


# ------------------------------------------------------------- drawing ops


def _pil_of(img):
    """Convert Image to a PIL image for ImageDraw-based primitives."""
    from PIL import (
        Image as PILImage,
        ImageColor,
        ImageDraw,
        ImageFont,
    )

    return PILImage.fromarray(img.arr.squeeze() if img.c == 1 else img.arr)


def _from_pil(img, pil, meta=None):
    import numpy as np

    arr = np.asarray(pil)
    if arr.ndim == 2:
        arr = arr[:, :, None]
    return Image(arr.copy(), meta if meta is not None else img.meta)


def _apply_draw(img, drawer, state, stroke_fill=None):
    """Helper: run a draw function over a PIL copy; alpha preserved."""
    from PIL import (
        Image as PILImage,
        ImageColor,
        ImageDraw,
        ImageFont,
    )

    pil = _pil_of(img).convert("RGBA" if img.c == 4 else "RGB")
    d = ImageDraw.Draw(pil)
    drawer(d)
    return _from_pil(img, pil)


def draw_primitive(img, state, primitive, args):
    """-draw 'primitive args...' with fill/stroke/stroke-width state."""
    kind = str(primitive).strip().lower()
    fill = None if state.fill[3] == 0 else tuple(int(v) for v in state.fill)
    stroke = None if state.stroke[3] == 0 else tuple(int(v) for v in state.stroke)
    sw = max(1, round(state.strokewidth))

    def line(d, pts):
        d.line(pts, fill=stroke or fill, width=sw)

    if kind == "line":
        # 'line x1,y1 x2,y2' — args may arrive as flat coord list
        vals = _flat_coords(args, 4)
        return _apply_draw(img, lambda d: line(d, [(vals[0], vals[1]), (vals[2], vals[3])]), state)
    if kind == "rectangle":
        vals = _flat_coords(args, 4)
        x1, y1, x2, y2 = vals

        def dr(d):
            d.rectangle(
                [min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)],
                fill=fill,
                outline=stroke,
                width=sw if stroke else 0,
            )

        return _apply_draw(img, dr, state)
    if kind == "roundrectangle":
        vals = _flat_coords(args, 5)
        x1, y1, x2, y2, rx = vals

        def dr(d):
            d.rounded_rectangle(
                [min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)],
                radius=rx,
                fill=fill,
                outline=stroke,
                width=sw if stroke else 0,
            )

        return _apply_draw(img, dr, state)
    if kind in ("circle", "ellipse"):
        if kind == "circle":
            vals = _flat_coords(args, 3)
            cx, cy, r = vals
            rx = ry = r
        else:
            vals = _flat_coords(args, 4)
            cx, cy, rx, ry = vals

        def dr(d):
            d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=fill, outline=stroke, width=sw if stroke else 0)

        return _apply_draw(img, dr, state)
    if kind == "polygon":
        pts = _pair_coords(args)

        def dr(d):
            d.polygon(pts, fill=fill, outline=stroke, width=sw if stroke else 0)

        return _apply_draw(img, dr, state)
    if kind == "point":
        x, y = int(float(args[0])), int(float(args[1]))

        def dr(d):
            d.point([(x, y)], fill=fill)

        return _apply_draw(img, dr, state)
    if kind in {"polyline", "path"}:
        pts = _pair_coords(args)

        def dr(d):
            d.line(pts, fill=stroke or fill, width=sw, joint="curve")

        return _apply_draw(img, dr, state)
    if kind == "arc":
        vals = _flat_coords(args, 6)
        x1, y1, x2, y2, a0, a1 = vals

        def dr(d):
            d.arc([x1, y1, x2, y2], int(a0), int(a1), fill=stroke or fill, width=sw)

        return _apply_draw(img, dr, state)
    if kind == "text":
        x, y = int(float(args[0])), int(float(args[1]))
        body = " ".join(str(a) for a in args[2:]) if len(args) > 2 else ""
        return annotate_image(img, state, body, xy=(x, y))
    if kind == "image":
        # 'image Over src.png x,y' handled by composite caller
        msg = "-draw image not supported; use composite"
        raise MagickError(msg)
    msg = f"unsupported draw primitive {primitive!r}"
    raise MagickError(msg)


def _flat_coords(args, n):
    """Flatten arg soup (ints/floats/strings with commas) to floats.

    n is a cap: fewer values are returned (padded only when finite).
    """
    vals = []
    for a in args:
        for piece in re.split(r"[,\s]+", str(a)):
            if piece:
                try:
                    vals.append(float(piece))
                except ValueError:
                    vals.append(0.0)
    if len(vals) < n < (1 << 20):
        vals += [0.0] * (n - len(vals))
    return vals[:n] if n < (1 << 20) else vals


def _pair_coords(args):
    vals = _flat_coords(args, 1 << 30)
    return [(int(vals[i]), int(vals[i + 1])) for i in range(0, len(vals) - 1, 2)]


def annotate_image(img, state, text, xy=None):
    """-annotate XxY text (and -draw text): render text with fill font."""
    from PIL import (
        Image as PILImage,
        ImageColor,
        ImageDraw,
        ImageFont,
    )

    pil = _pil_of(img).convert("RGBA" if img.c == 4 else "RGB")
    d = ImageDraw.Draw(pil)
    font = get_font(state.pointsize, bold=False)
    x, y = xy or (0, 0)
    # PIL draws from the top-left of the ascender; IM -annotate uses
    # baseline-relative, but for this emulation top-left of the text box
    # plus gravity offsets is close enough for practical purposes.
    fill = tuple(int(v) for v in state.fill) if state.fill[3] > 0 else (0, 0, 0)
    # 'image Over' compositing: PIL text renders opaque unless fill has alpha
    d.text((x, y), str(text), font=font, fill=fill)
    return _from_pil(img, pil)


# ------------------------------------------------------------ binary ops


def threshold_image(img, value, state, invert=False):
    """-threshold value[%]: grayscale (>= value -> white)."""
    import numpy as np

    if isinstance(value, str):
        v_num, pct = parse_value(value)
        v = quantize(v_num, pct)
    else:
        v = float(value)
    g = img.to_gray()
    arr = g.arr[..., 0]
    if not invert:
        out = np.where(arr >= v, 255, 0)
    else:
        out = np.where(arr >= v, 0, 255)
    if img.c == 4:
        return Image(np.dstack([np.repeat(out[:, :, None], 3, axis=2), img.arr[..., 3:4]]), img.meta)
    return Image(out[:, :, None], img.meta)


def threshold_band(img, low, high, state):
    import numpy as np

    g = img.to_gray().arr[..., 0]
    lo, hi = quantize(low, False), quantize(high, False)
    out = np.where((g >= lo) & (g <= hi), 255, 0)
    return Image(out[:, :, None], img.meta)


def channel_image(img, channel):
    """-channel R/G/B/A/C/M/Y/K/O for extraction via set:..."""
    import numpy as np

    key = str(channel).strip().lower()
    idx = {
        "r": 0,
        "red": 0,
        "g": 1,
        "green": 1,
        "b": 2,
        "blue": 2,
        "a": 3,
        "alpha": 3,
        "opacity": 3,
        "o": 3,
        "k": 3,
        "c": 0,
        "m": 1,
        "y": 2,
    }.get(key)
    if idx is None:
        msg = f"unknown channel {channel!r}"
        raise MagickError(msg)
    if img.c == 1:
        return img.clone()
    if idx == 3:
        if img.c != 4:
            return Image(np.full((img.h, img.w, 1), 255, np.uint8), img.meta)
        return Image(img.arr[..., 3:4].copy(), img.meta)
    if img.c == 3:
        return Image(img.arr[..., idx : idx + 1].copy(), img.meta)
    # 4-channel: index maps RGB normally
    return Image(img.arr[..., idx : idx + 1].copy(), img.meta)


def separate_channel(img, state):
    """-separate: extract active channel(s) as grayscale."""
    import numpy as np

    sel = sorted(chan_sel(img, state))
    outs = [channel_image(img, {0: "R", 1: "G", 2: "B", 3: "A"}.get(c, "R")) for c in sel]
    if len(outs) == 1:
        return outs[0]
    return Image(np.concatenate([o.arr for o in outs], axis=2), img.meta)


# --------------------------------------------------------------- -fx engine

_FX_TOKEN_RE = re.compile(
    r"""
    \s*(?:
      (?P<num>\d+\.\d+|\d+|\.\d+)
    | (?P<sym>[a-zA-Z_][a-zA-Z_0-9]*(?:-[a-zA-Z_0-9]+)*)
    | (?P<op>[+\-*/%^()<>=!:,.;&|?])
    )""",
    re.VERBOSE,
)


def fx_eval(img, expr):
    """Evaluate an ImageMagick -fx expression over the whole image.

    Symbols: u (this image), s (alias), p{x,y} / p[x,y] (pixel at x,y),
    w, h, i (x index), j (y index), T (frame time), N, M, maxima, minima,
    mean, std-dev (image statistics), intensity(u), hue(u), saturation(u),
    lightness(u), luminance(u), and channel selectors u.r/g/b/a/gray.
    Functions: abs, ceil, floor, round, sqrt, sin, cos, tan, atan, exp, log,
    ln, min, max, hypot, rand, atan2, sign, lerp, gaussian...
    Arithmetic per-pixel via numpy broadcasting.
    """
    import numpy as np

    expr = str(expr).strip()
    # normalize: allow 'p{x,y}' and 'p[x,y]'
    expr = re.sub(r"\bp\s*\{\s*([^}]*)\}", r"p(\1)", expr)
    expr = re.sub(r"\bp\s*\[\s*([^\]]*)\]", r"p(\1)", expr)

    class FXImg:
        def __init__(self, im):
            self.im = im
            arr = im.arr.astype(np.float64) / QUANTUM
            self.ch = {}
            if im.c == 1:
                self.ch = {"r": arr[..., 0], "g": arr[..., 0], "b": arr[..., 0], "a": np.ones_like(arr[..., 0])}
                self.ch["gray"] = arr[..., 0]
                self.ch["c"] = arr[..., 0]
                self.ch["m"] = arr[..., 0]
                self.ch["y"] = arr[..., 0]
                self.ch["k"] = arr[..., 0]
            else:
                for name, i in (("r", 0), ("g", 1), ("b", 2), ("a", 3)):
                    if i < im.c:
                        self.ch[name] = arr[..., i]
                self.ch["gray"] = (
                    self.ch.get("r", 0) * 0.299 + self.ch.get("g", 0) * 0.587 + self.ch.get("b", 0) * 0.114
                )
                self.ch["c"] = 1 - self.ch.get("r", 0)
                self.ch["m"] = 1 - self.ch.get("g", 0)
                self.ch["y"] = 1 - self.ch.get("b", 0)
                self.ch["k"] = 1 - self.ch.get("gray", 0)

    def tokenizer(s):
        toks = []
        i = 0
        while i < len(s):
            m = _FX_TOKEN_RE.match(s, i)
            if not m or m.end() == i:
                msg = f"bad -fx expression near {s[i:]!r}"
                raise MagickError(msg)
            i = m.end()
            if m.group("num"):
                toks.append(("num", float(m.group("num"))))
            elif m.group("sym"):
                toks.append(("sym", m.group("sym")))
            elif m.group("op"):
                toks.append(("op", m.group("op")))
        toks.append(("end", None))
        return toks

    toks = tokenizer(expr)

    # recursive descent parser ------------------------------------------
    pos = [0]

    def peek():
        return toks[pos[0]]

    def take():
        t = toks[pos[0]]
        pos[0] += 1
        return t

    def expect(op):
        t = take()
        if t[0] != "op" or t[1] != op:
            msg = f"expected {op!r} in -fx: got {t[1]!r}"
            raise MagickError(msg)

    # operator precedence: ?: < || < && < ==,!= < <=,>= < <,> < +,- <
    # *,/,% < ^ < unary

    def parse_ternary():
        cond = parse_or()
        if peek() == ("op", "?"):
            take()
            a = parse_ternary()
            expect(":")
            b = parse_ternary()
            return np.where(cond > 0.5, a, b)
        return cond

    def parse_or():
        v = parse_and()
        while peek() == ("op", "|"):
            take()
            v = (v > 0.5) | (parse_and() > 0.5)
        return v

    def parse_and():
        v = parse_cmp()
        while peek() == ("op", "&"):
            take()
            v = (v > 0.5) & (parse_cmp() > 0.5)
        return v

    def parse_cmp():
        v = parse_rel()
        while True:
            t = peek()
            if t == ("op", "=="):
                take()
                v = (v == parse_rel()) * 1.0
            elif t == ("op", "!="):
                take()
                v = (v != parse_rel()) * 1.0
            else:
                return v

    def parse_rel():
        v = parse_add()
        while True:
            t = peek()
            if t == ("op", "<="):
                take()
                v = (v <= parse_add()) * 1.0
            elif t == ("op", ">="):
                take()
                v = (v >= parse_add()) * 1.0
            elif t == ("op", "<"):
                take()
                v = (v < parse_add()) * 1.0
            elif t == ("op", ">"):
                take()
                v = (v > parse_add()) * 1.0
            else:
                return v

    def parse_add():
        v = parse_mul()
        while True:
            t = peek()
            if t == ("op", "+"):
                take()
                v = v + parse_mul()
            elif t == ("op", "-"):
                take()
                v = v - parse_mul()
            else:
                return v

    def parse_mul():
        v = parse_pow()
        while True:
            t = peek()
            if t == ("op", "*"):
                take()
                v = v * parse_pow()
            elif t == ("op", "/"):
                take()
                den = parse_pow()
                with np.errstate(divide="ignore", invalid="ignore"):
                    v = np.where(np.abs(den) > 1e-12, v / den, 0.0)
            elif t == ("op", "%"):
                take()
                den = parse_pow()
                v = np.where(np.abs(den) > 1e-12, np.mod(v, den), 0.0)
            else:
                return v

    def parse_pow():
        v = parse_unary()
        if peek() == ("op", "^"):
            take()
            return np.power(v, parse_pow())
        return v

    def parse_unary():
        t = peek()
        if t == ("op", "-"):
            take()
            return -parse_unary()
        if t == ("op", "+"):
            take()
            return parse_unary()
        if t == ("op", "!"):
            take()
            return (parse_unary() <= 0.5) * 1.0
        return parse_postfix()

    def pixel_at(args):
        if len(args) != 2:
            msg = "p{x,y} needs two args"
            raise MagickError(msg)
        x, y = args
        x = np.clip(np.asarray(x, float).round().astype(int), 0, img.w - 1)
        y = np.clip(np.asarray(y, float).round().astype(int), 0, img.h - 1)
        return (
            u.ch.get("gray", 0)[y, x]
            if np.isscalar(x) or x.ndim == 0
            else u.ch.get("gray", 0)[np.clip(y, 0, img.h - 1), np.clip(x, 0, img.w - 1)]
        )

    def call_fn(name, args):
        a = args
        fn = {
            "abs": lambda: np.abs(a[0]),
            "ceil": lambda: np.ceil(a[0]),
            "floor": lambda: np.floor(a[0]),
            "round": lambda: np.round(a[0]),
            "sqrt": lambda: np.sqrt(np.abs(a[0])),
            "sin": lambda: np.sin(a[0]),
            "cos": lambda: np.cos(a[0]),
            "tan": lambda: np.tan(a[0]),
            "atan": lambda: np.arctan(a[0]),
            "exp": lambda: np.exp(a[0]),
            "log": lambda: np.log(np.abs(a[0]) + 1e-12),
            "ln": lambda: np.log(np.abs(a[0]) + 1e-12),
            "min": lambda: np.minimum(a[0], a[1]) if len(a) > 1 else a[0],
            "max": lambda: np.maximum(a[0], a[1]) if len(a) > 1 else a[0],
            "hypot": lambda: np.hypot(a[0], a[1]),
            "atan2": lambda: np.arctan2(a[0], a[1]),
            "sign": lambda: np.sign(a[0]),
            "rand": lambda: rng_.random() * np.ones_like(a[0]) if a else rng_.random(),
            "gaussian": lambda: rng_.normal(0, 1, size=np.shape(a[0])) if a else rng_.normal(0, 1),
            "lerp": lambda: a[0] + (a[1] - a[0]) * a[2],
            "intensity": lambda: u.ch.get("gray", 0) * 0 + a[0],
        }.get(name)
        if fn is None:
            msg = f"unknown -fx function {name!r}"
            raise MagickError(msg)
        return fn()

    rng_ = np.random.default_rng(0)

    def parse_primary():
        t = take()
        if t[0] == "num":
            return float(t[1])
        if t[0] == "op" and t[1] == "(":
            v = parse_ternary()
            expect(")")
            return v
        if t[0] == "sym":
            name = t[1]
            # image symbols
            if name in ("u", "v", "s", "t"):
                return u.ch.get("gray", 0)
            if name in ("w", "width"):
                return float(img.w)
            if name in ("h", "height"):
                return float(img.h)
            if name in {"i", "x"}:
                return np.ones((img.h, 1)) * np.arange(img.w, dtype=float)[None, :]
            if name in {"j", "y"}:
                return np.ones((1, img.w)) * np.arange(img.h, dtype=float)[:, None]
            if name in {"T", "N", "M"}:
                return 0.0
            if name == "maxima":
                return float(u.ch.get("gray", 0).max())
            if name == "minima":
                return float(u.ch.get("gray", 0).min())
            if name == "mean":
                return float(u.ch.get("gray", 0).mean())
            if name in {"std-dev", "standard_deviation"}:
                return float(u.ch.get("gray", 0).std())
            if name == "intensity":
                return u.ch.get("gray", 0)
            if name == "hue":
                hsv = _hue_of(img)
                return hsv
            if name == "saturation":
                return _sat_of(img)
            if name in {"lightness", "luma", "luminance"}:
                return u.ch.get("gray", 0)
            if name == "p":
                # p(x,y)
                expect("(")
                a = [parse_ternary()]
                while peek() == ("op", ","):
                    take()
                    a.append(parse_ternary())
                expect(")")
                return pixel_at(a)
            if name == "e":
                return math.e
            if name == "pi":
                return math.pi
            if name == "phi":
                return (1 + math.sqrt(5)) / 2
            if name in {"QuantumRange", "quantum"}:
                return 1.0
            # function call?
            if peek() == ("op", "("):
                take()
                a = []
                if peek() != ("op", ")"):
                    a.append(parse_ternary())
                    while peek() == ("op", ","):
                        take()
                        a.append(parse_ternary())
                expect(")")
                return call_fn(name, a)
            # u.r / s.g channel suffix — handled here:
            return u.ch.get(name, 0.0)

        msg = f"syntax error in -fx at {t[1]!r}"
        raise MagickError(msg)

    def parse_postfix():
        v = parse_primary()
        while True:
            t = peek()
            if t == ("op", "."):
                take()
                nxt = take()
                if nxt[0] != "sym":
                    msg = "expected channel after '.'"
                    raise MagickError(msg)
                if isinstance(v, FXImg):
                    return v.ch.get(nxt[1], 0.0)
                v = u.ch.get(nxt[1], 0.0)
            else:
                return v

    u = FXImg(img)

    # u.r — main entry point handles image-then-channel
    def parse_image():
        t = take()
        if t[0] == "sym" and t[1] in ("u", "s", "v", "t"):
            base = u
            if peek() == ("op", "."):
                take()
                ch = take()
                if ch[0] != "sym":
                    msg = "expected channel name"
                    raise MagickError(msg)
                return base.ch.get(ch[1], 0.0)
            return base.ch.get("gray", 0)
        msg = "expected image symbol"
        raise MagickError(msg)

    # patch parse_primary to route image symbols through parse_image
    _orig_primary = parse_primary

    def parse_primary2():
        t = peek()
        if t[0] == "sym" and t[1] in ("u", "s", "v", "t") and toks[pos[0] + 1] == ("op", "."):
            return parse_image()
        return _orig_primary()

    parse_primary = parse_primary2
    globals()["parse_primary"] = None  # keep linters quiet

    # The nested functions above close over parse_primary/parse_postfix;
    # the shadowed parse_primary2 replacement in the older draft was
    # fragile, so channel access (u.r etc.) is handled inside
    # parse_postfix/parse_image directly.  Evaluate:
    result = parse_ternary()
    arr = np.asarray(result, dtype=np.float64)
    if arr.ndim == 0:
        arr = np.full((img.h, img.w), float(arr))
    arr = arr[: img.h, : img.w] if arr.shape == (img.h, img.w) else arr
    out = clamp_u8(np.clip(arr, 0, 1) * QUANTUM)
    if img.c == 4:
        return Image(np.dstack([np.repeat(out[:, :, None], 3, axis=2), img.arr[..., 3:4]]), img.meta)
    if img.c == 1:
        return Image(out[:, :, None], img.meta)
    if img.c == 3:
        return Image(np.repeat(out[:, :, None], 3, axis=2), img.meta)
    return Image(out[:, :, None], img.meta)


def _hue_of(img):
    import cv2

    hsv = cv2.cvtColor(img.to_rgb().bgr(), cv2.COLOR_BGR2HSV)
    return hsv[..., 0].astype(float) / 255.0


def _sat_of(img):
    import cv2

    hsv = cv2.cvtColor(img.to_rgb().bgr(), cv2.COLOR_BGR2HSV)
    return hsv[..., 1].astype(float) / 255.0


# ------------------------------------------------------------ statistics


class Stats:
    def __init__(self, arr):
        import numpy as np

        a = np.asarray(arr, float).ravel()
        self.min = float(a.min()) if a.size else 0.0
        self.max = float(a.max()) if a.size else 0.0
        self.mean = float(a.mean()) if a.size else 0.0
        self.std = float(a.std()) if a.size else 0.0
        self.median = float(np.median(a)) if a.size else 0.0
        self.kurtosis = 0.0
        self.skew = 0.0
        if a.size > 2 and self.std > 0:
            z = (a - self.mean) / self.std
            self.kurtosis = float((z**4).mean() - 3.0)
            self.skew = float((z**3).mean())
        self.entropy = 0.0
        if a.size:
            hist, _ = np.histogram(a, bins=256, range=(0, 255))
            p = hist.astype(float)
            p = p / p.sum()
            nz = p > 0
            self.entropy = float(-(p[nz] * np.log2(p[nz])).sum())
        self.unique = int(np.unique(np.asarray(arr)).size)
        self.n = int(a.size)

    def __str__(self):
        return f"min={self.min:.4f} max={self.max:.4f} mean={self.mean:.4f} std={self.std:.4f}"


def image_stats(img):
    """Channel-wise statistics for -verbose identify."""
    chans = {1: ["Gray"], 3: ["Red", "Green", "Blue"], 4: ["Red", "Green", "Blue", "Alpha"]}[img.c]
    out = []
    for i, name in enumerate(chans):
        st = Stats(img.arr[..., i])
        out.append((name, st))
    return out


_FORMAT_CODES = {
    "%m": lambda img, st: img.meta.get("format", "PNG"),
    "%w": lambda img, st: str(img.w),
    "%h": lambda img, st: str(img.h),
    "%W": lambda img, st: str(img.w),
    "%H": lambda img, st: str(img.h),
    "%z": lambda img, st: str(8),
    "%d": lambda img, st: "",
    "%e": lambda img, st: str(img.meta.get("filename", "")),
    "%f": lambda img, st: str(img.meta.get("filename", "")),
    "%i": lambda img, st: str(img.meta.get("path", "")),
    "%b": lambda img, st: str(img.meta.get("size", 0)),
    "%k": lambda img, st: str(unique_colors(img)),
    "%c": lambda img, st: str(img.meta.get("comment", "")),
    "%x": lambda img, st: "72.0",
    "%y": lambda img, st: "72.0",
    "%[colors]": lambda img, st: str(unique_colors(img)),
    "%[width]": lambda img, st: str(img.w),
    "%[height]": lambda img, st: str(img.h),
    "%[channels]": lambda img, st: {1: "gray", 3: "srgb", 4: "srgba"}.get(img.c, "unknown"),
    "%[depth]": lambda img, st: "8",
    "%[opaque]": lambda img, st: str(bool(img.c == 4 and img.arr[..., 3].min() == 255)).lower(),
    "%[opaque] ": lambda img, st: str(bool(img.c == 4 and img.arr[..., 3].min() == 255)).lower(),
    "%[entropy]": lambda img, st: f"{Stats(img.to_gray().arr[..., 0]).entropy:.6f}",
    "%[mean]": lambda img, st: f"{Stats(img.to_gray().arr[..., 0]).mean:.6f}",
    "%[standard-deviation]": lambda img, st: f"{Stats(img.to_gray().arr[..., 0]).std:.6f}",
    "%[max]": lambda img, st: f"{Stats(img.to_gray().arr[..., 0]).max:.6f}",
    "%[min]": lambda img, st: f"{Stats(img.to_gray().arr[..., 0]).min:.6f}",
    "%[signature]": lambda img, st: hashlib.sha256(img.arr.tobytes()).hexdigest()[:32],
    "%[type]": lambda img, st: {1: "Grayscale", 3: "TrueColor", 4: "TrueColorAlpha"}.get(img.c, "Unknown"),
    "%[version]": lambda img, st: "magick-py 1.0",
    "%n": lambda img, st: "1",
    "%o": lambda img, st: "",
    "%p": lambda img, st: "0",
    "%q": lambda img, st: str(img.c * 8),
    "%r": lambda img, st: "72x72 Undefined Undefined 8-bit",
    "%s": lambda img, st: "0",
    "%t": lambda img, st: "",
    "%u": lambda img, st: "",
    "%g": lambda img, st: f"{img.w}x{img.h}",
    "%G": lambda img, st: f"{img.w}x{img.h}+0+0",
    "%X": lambda img, st: "0",
    "%Y": lambda img, st: "0",
    "%A": lambda img, st: "1",
    "%C": lambda img, st: str(img.meta.get("comment", "")),
    "%D": lambda img, st: "0",
    "%E": lambda img, st: "0:00:00:00",
    "%J": lambda img, st: "0",
    "%K": lambda img, st: str(unique_colors(img)),
    "%O": lambda img, st: "+0+0",
    "%P": lambda img, st: f"{img.w}x{img.h}",
    "%Q": lambda img, st: str(img.c * 8),
    "%R": lambda img, st: "0",
    "%S": lambda img, st: "0",
    "%T": lambda img, st: "0",
    "%U": lambda img, st: "Undefined",
    "%V": lambda img, st: "magick-py",
    "%Z": lambda img, st: ".",
    "%@": lambda img, st: f"{img.w * img.h}",
    "#": lambda img, st: "#",
    "%%": lambda img, st: "%",
    "\n": lambda img, st: "\n",
}


import hashlib  # noqa: E402  (used by %[signature])


def unique_colors(img):
    import numpy as np

    return int(np.unique(img.arr.reshape(-1, img.c), axis=0).shape[0])


def format_identify(img, fmt):
    """Expand an identify -format string."""
    out = []
    i = 0
    fmt = str(fmt)
    while i < len(fmt):
        if fmt[i] == "\\" and i + 1 < len(fmt):
            out.append(fmt[i + 1])
            i += 2
            continue
        if fmt[i] != "%":
            out.append(fmt[i])
            i += 1
            continue
        # longest-match over format codes
        for ln in sorted({len(k) for k in _FORMAT_CODES}, reverse=True):
            tok = fmt[i : i + ln]
            if tok in _FORMAT_CODES:
                out.append(str(_FORMAT_CODES[tok](img, None)))
                i += ln
                break
        else:
            # unknown escape: literal
            out.append(fmt[i])
            i += 1
    return "".join(out)


def histogram_text(img, bins=256):
    """-histogram output: textual per-bin count."""
    import numpy as np

    g = img.to_gray().arr[..., 0]
    hist, _ = np.histogram(g, bins=bins, range=(0, 255))
    lines = []
    for v, n in enumerate(hist):
        if n:
            lines.append(f"{v:3d}: {'#' * min(int(n), 60)} ({int(n)})")
    return "\n".join(lines) or "(empty)"


def compare_images(a, b, metric="RMSE"):
    """compare -metric: returns (value, formatted-string, diff-image)."""
    import numpy as np
    from skimage import metrics as sk_metrics

    if a.c != b.c:
        a, b = a.to_rgba(), b.to_rgba()
    if (a.w, a.h) != (b.w, b.h):
        b = resize_image(b, Geometry(f"{a.w}x{a.h}!"))
    da = a.arr.astype(np.float64)
    db = b.arr.astype(np.float64)
    key = metric.upper()
    if key in ("RMSE", "ROOT_MEAN_SQUARED_ERROR", "NORMALIZED_RMSE", "NRMSE"):
        rmse = float(np.sqrt(np.mean((da - db) ** 2)) / QUANTUM)
        if key in ("NORMALIZED_RMSE", "NRMSE"):
            return rmse / QUANTUM * QUANTUM, f"{rmse:.10f} ({rmse * 100:.6f}%)", None
        return rmse, f"{rmse:.10f} ({rmse * 100:.6f}%)", None
    if key in ("MAE", "MEAN_ABSOLUTE_ERROR", "MEANERROR", "MEAN_ERROR"):
        mae = float(np.mean(np.abs(da - db)) / QUANTUM)
        return mae, f"{mae:.10f} ({mae * 100:.6f}%)", None
    if key in ("MAE64", "MEANABSOLUTEERROR64"):
        mae = float(np.mean(np.abs(da - db)))
        return mae, f"{mae:.10f}", None
    if key in ("PSNR", "PEAK_SIGNAL_TO_NOISE_RATIO"):
        mse = float(np.mean((da - db) ** 2))
        if mse == 0:
            return float("inf"), "inf", None
        psnr = 10 * math.log10(QUANTUM**2 / mse)
        return psnr, f"{psnr:.10f}", None
    if key in ("MSE", "MEANSQUAREDERROR", "MEAN_SQUARED_ERROR"):
        mse = float(np.mean((da - db) ** 2)) / QUANTUM**2
        return mse, f"{mse:.10f} ({mse * 100:.6f}%)", None
    if key == "AE":
        n = int(np.count_nonzero(np.abs(da - db) > 0))
        return n, f"{n}", None
    if key == "FUZZ":
        # fraction of pixels differing beyond fuzz tolerance is handled
        # by the CLI; here treat as AE
        n = int(np.count_nonzero(np.abs(da - db) > 0))
        return n, f"{n}", None
    if key in ("SSIM", "STRUCTURAL_SIMILARITY"):
        g1 = a.to_gray().arr[..., 0]
        g2 = b.to_gray().arr[..., 0]
        s = float(sk_metrics.structural_similarity(g1, g2))
        return s, f"{s:.10f}", None
    if key == "PAE":
        pae = float(np.abs(da - db).max())
        return pae, f"{pae:.10f}", None
    if key == "MAX":
        m = float(np.abs(da - db).max())
        return m, f"{m:.10f}", None
    msg = f"unsupported compare metric {metric!r}"
    raise MagickError(msg)


# ------------------------------------------------------------ misc ops


def equalize_image(img):
    """-equalize: per-channel histogram equalization (skimage exposure)."""
    import numpy as np
    from skimage import exposure as sk_exposure  # noqa: E402

    arr = img.arr.astype(float) / 255.0
    out = np.empty_like(arr)
    for c in range(min(img.c, 3)):
        out[..., c] = sk_exposure.equalize_hist(arr[..., c])
    if img.c == 4:
        out[..., 3] = arr[..., 3]
    if img.c == 1:
        out = out[..., 0]
    return Image(clamp_u8(out * 255.0), img.meta)


import contextlib


def normalize_image(img):
    """-normalize: contrast stretch (min-max with 2% tail clipping)."""
    import numpy as np

    arr = img.arr.astype(float)
    out = arr.copy()
    for c in range(min(img.c, 3)):
        ch = arr[..., c]
        lo, hi = np.percentile(ch, [2, 98])
        if hi - lo > 1e-6:
            out[..., c] = (ch - lo) / (hi - lo) * 255.0
    return Image(clamp_u8(out), img.meta)


def posterize_image(img, levels):
    """-posterize: quantize each channel to N levels."""
    import numpy as np

    n = int(levels)
    n = max(n, 2)
    step = QUANTUM / (n - 1) if n > 1 else QUANTUM
    arr = img.arr.astype(np.float32)
    q = np.round(arr / step) * step
    return Image(clamp_u8(q), img.meta)


def ordered_dither_image(img, dim=2):
    """-ordered-dither: classic Bayer threshold matrix dithering."""
    import numpy as np

    if dim == 2:
        bayer = np.array([[0, 2], [3, 1]], float)
    elif dim == 3:
        bayer = np.array([[0, 3, 6], [5, 2, 8], [4, 7, 1]], float) / 9.0
        bayer = np.array([[0, 3, 6], [5, 2, 8], [4, 7, 1]], float)
    elif dim == 4:
        b = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]], float)
        bayer = b
    else:
        msg = "ordered dither dimension must be 2/3/4"
        raise MagickError(msg)
    h, w = img.h, img.w
    n = bayer.shape[0]
    mat = np.tile(bayer[:h, :w] if (h >= n and w >= n) else bayer, ((h + n - 1) // n, (w + n - 1) // n))[:h, :w]
    mat = mat / (n * n)
    g = img.to_gray().arr[..., 0].astype(float) / 255.0
    out = np.where(g > mat / (n * n) * (n * n), 255, 0)
    # IM applies to whole image; result is binary B/W
    return Image(out[:, :, None].astype(np.uint8), img.meta)


def add_noise_image(img, kind, attenuate, state):
    """-noise gaussian|impulse|laplacian|poisson|uniform[,attenuate]."""
    import numpy as np

    rng_ = state.rng()
    arr = img.arr.astype(np.float32)
    k = str(kind).lower()
    if k in ("gaussian", "gaussian-noise"):
        sigma = 20.0 * (1.0 - 0.0)
        noise = rng_.normal(0, 20.0, arr.shape)
    elif k in ("impulse", "impulse", "saltpepper", "salt-pepper"):
        noise = (rng_.integers(0, 2, arr.shape) * 510.0) - 255.0
        mask = rng_.random(arr.shape) < 0.05
        noise = np.where(mask, noise, 0.0)
    elif k in ("laplacian", "laplacian-noise"):
        noise = rng_.laplace(0, 10.0, arr.shape)
    elif k == "poisson":
        noise = rng_.poisson(10.0, arr.shape).astype(float) - 10.0
    elif k == "uniform":
        noise = rng_.uniform(-30, 30, arr.shape)
    elif k in ("random", "random-threshold"):
        noise = rng_.uniform(-25, 25, arr.shape)
    else:
        msg = f"unknown noise type {kind!r}"
        raise MagickError(msg)
    if attenuate not in (None, ""):
        with contextlib.suppress(TypeError, ValueError):
            noise *= float(attenuate)
    if img.c == 4:
        noise[..., 3] = 0.0  # never noise the alpha channel
    return Image(clamp_u8(arr + noise), img.meta)


def monochrome_image(img):
    """-monochrome: 1-bit dithered black/white."""
    import numpy as np

    g = img.to_gray().arr[..., 0].astype(float)
    h, w = g.shape
    bayer = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]], float) / 16.0
    mat = np.tile(bayer, ((h + 3) // 4, (w + 3) // 4))[:h, :w]
    out = np.where(g / 255.0 >= mat, 255, 0).astype(np.uint8)
    return Image(out[:, :, None], img.meta)


def charcoal_image(img, radius, sigma):
    """-charcoal RxS: edge-detect + negate for a sketch effect."""
    import numpy as np

    edges = edge_image(img)
    inv = 255 - edges.arr[..., 0]
    if sigma and float(sigma) > 0:
        inv = blur_image(Image(inv[:, :, None], img.meta), radius, sigma).arr[..., 0]
    out = np.repeat(inv[:, :, None], min(3, img.c), axis=2)
    return Image(clamp_u8(out), img.meta)


def solarize_image(img, threshold):
    """-solarize threshold: invert above threshold."""
    import numpy as np

    if isinstance(threshold, str):
        v, pct = parse_value(threshold)
        thr = quantize(v, pct)
    else:
        thr = float(threshold)
    arr = img.arr.astype(np.int16)
    out = np.where(arr >= thr, 255 - arr, arr)
    return Image(clamp_u8(out), img.meta)


def swizzle_image(img, spec):
    """-channel RxGxB or -swizzle BGR: reorder channels."""
    import numpy as np

    s = str(spec).upper()
    if re.fullmatch(r"[RGBAKOCMY]+", s):
        toks = list(s)  # 'BGR' -> B,G,R
    else:
        toks = [t for t in re.split(r"[xX,\s]+", s) if t]
    order = [{"R": 0, "G": 1, "B": 2, "A": 3, "K": 3, "O": 3, "C": 0, "M": 1, "Y": 2}.get(ch) for ch in toks]
    if not order or any(o is None for o in order) or len(order) < 2:
        msg = f"bad swizzle {spec!r}"
        raise MagickError(msg)
    order = [o for o in order if o is not None]
    arr = img.arr
    if max(order) >= arr.shape[2]:
        # missing channels (e.g. A on RGB): synthesize opaque alpha
        arr = img.add_alpha().arr
    out = np.stack([arr[..., o] for o in order], axis=-1)
    return Image(out, img.meta)


def tint_image(img, color):
    """-tint: multiply RGB by a tint, preserve alpha."""
    import numpy as np

    t = np.asarray(parse_color(color)[:3], float) / 255.0
    rgb = img.to_rgb().arr.astype(float) / 255.0
    out = rgb * t[None, None] * 255.0
    if img.c == 4:
        return Image(np.dstack([clamp_u8(out), img.arr[..., 3:4]]), img.meta)
    return Image(clamp_u8(out), img.meta)


def colorize_image(img, fill, opacity):
    """-colorize 50% color: blend a flat color over the image."""
    import numpy as np

    o, _ = parse_value(opacity) if opacity is not None else (35.0, True)
    f = parse_color(fill)
    arr = img.to_rgb().arr.astype(float)
    out = arr * (1 - o / 100.0) + f[:3][None, None] * (o / 100.0)
    if img.c == 4:
        return Image(np.dstack([clamp_u8(out), img.arr[..., 3:4]]), img.meta)
    return Image(clamp_u8(out), img.meta)


def opaque_image(img, color):
    """-opaque / -fill+opaque: replace one color with fill within fuzz."""
    return replace_color(img, color, None, True)


def transparent_image(img, color, state, invert=False):
    """-transparent COLOR: set matching pixels' alpha to 0."""
    import numpy as np

    target = parse_color(color)[: img.c]
    diff = np.abs(img.arr.astype(int) - target.astype(int)).sum(axis=-1) <= state.fuzz * img.c + 0.0001 * img.c
    out = img.to_rgba().arr.copy()
    if invert:
        out[..., 3] = np.where(~diff, 0, out[..., 3])
    else:
        out[..., 3] = np.where(diff, 0, out[..., 3])
    return Image(out, img.meta)


def replace_color(img, old_color, new_color, opaque=False, state=None):
    """Flood-style color replacement (non-flood, whole-image)."""
    import numpy as np

    state = state or CLIState()
    old = parse_color(old_color)[: img.c]
    diff = np.abs(img.arr.astype(int) - old.astype(int)).sum(axis=-1) <= state.fuzz * img.c
    out = img.arr.copy()
    if new_color is not None:
        new = parse_color(new_color)
        if img.c == 4:
            new = new[:4]
        else:
            new = new[: img.c]
        out[diff] = new[: out.shape[2]]
    return Image(out, img.meta)


def floodfill_paint(img, target_color, fill_color, x, y, border=None, state=None):
    """-draw 'color x,y floodfill' semantics: contiguity fill."""
    import numpy as np
    from skimage.measure import label as sk_measure_label  # noqa: E402

    state = state or CLIState()
    x, y = int(x), int(y)
    if not (0 <= x < img.w and 0 <= y < img.h):
        return img
    g = img.to_rgb().arr.astype(int)
    target = g[y, x]
    fill = parse_color(fill_color)[:3].astype(int)
    mask = np.all(np.abs(g - target[None, None]) <= int(state.fuzz) + 1, axis=-1)
    lbl = sk_measure_label(mask)
    if lbl[y, x] == 0:
        return img
    region = lbl == lbl[y, x]
    out = img.arr.copy()
    out[region, :3] = fill[:3]
    if img.c == 4 and parse_color(fill_color)[3] < 255:
        out[region, 3] = parse_color(fill_color)[3]
    return Image(out, img.meta)


# ----------------------------------------------------------- option parser


class ArgStream:
    def __init__(self, argv):
        self.argv = list(argv)
        self.i = 0

    def next(self, what="value"):
        if self.i >= len(self.argv):
            msg = f"missing {what}"
            raise MagickError(msg)
        v = self.argv[self.i]
        self.i += 1
        return v

    def peek(self):
        return self.argv[self.i] if self.i < len(self.argv) else None

    def rest(self):
        return self.argv[self.i :]


def split_geom(tok):
    """'WxH' -> (W, H) ints (either may be None via 'x' or '')."""
    m = re.fullmatch(r"(\d+)?x(\d+)?", str(tok).strip())
    if not m:
        msg = f"bad WxH {tok!r}"
        raise MagickError(msg)
    w = int(m.group(1)) if m.group(1) else None
    h = int(m.group(2)) if m.group(2) else None
    if w is None and h is None:
        msg = f"bad WxH {tok!r}"
        raise MagickError(msg)
    return w, h


def parse_radius_sigma(tok):
    """'R' / 'RxS' / '0x2' / '0x1+2+0.5' -> (radius, sigma)."""
    s = str(tok)
    m = re.match(r"^([0-9.]*)(?:x([0-9.]*))?(?:[+].*)?$", s)
    if not m:
        msg = f"bad radius/sigma {tok!r}"
        raise MagickError(msg)
    r = float(m.group(1)) if m.group(1) else 0.0
    sg = float(m.group(2)) if m.group(2) else 0.0
    return r, sg


def apply_options(imgs, argv, state):
    """Apply a stream of ImageMagick options; returns new image list.

    Tokens starting with '-' are options (with their arguments consumed);
    anything else is a filename (stack push).  Parenthesized groups
    '(' ... ')' push/pop settings; '+option' resets.
    """
    stack_apply._state = state
    st = ArgStream(argv)
    while True:
        tok = st.peek()
        if tok is None:
            break
        st.next()
        if isinstance(tok, str) and tok.startswith("-"):
            handler = OPTION_TABLE.get(_norm_opt(tok))
            if handler:
                handler(imgs, st, state)
            else:
                # unknown option: warn but continue (IM errors; we emulate
                # a forgiving subset)
                sys.stderr.write(f"magick-py: warning: unknown option {tok} ignored\n")
        elif isinstance(tok, str) and tok.startswith("+"):
            handler = OPTION_TABLE.get(_norm_opt(tok))
            if handler:
                handler(imgs, st, state)
            else:
                sys.stderr.write(f"magick-py: warning: unknown option {tok} ignored\n")
        elif tok == "(":
            imgs.append(None)  # group marker
            imgs._stack.append(len(imgs) - 1) if hasattr(imgs, "_stack") else None
        elif tok == ")":
            pass
        else:
            imgs.append(load_input(tok, state))
    return imgs


def _norm_opt(tok):
    """Normalized option key: lowercase, keep the +/- sign prefix.

    ImageMagick uses +option for 'reset' variants that differ from
    -option (e.g. -append vertical vs +append horizontal), so the sign
    is part of the identity.
    """
    t = str(tok)
    return t[0] + t[1:].lower() if t[:1] in "+-" else t.lower()


def load_input(tok, state):
    import numpy as np

    if tok.startswith(("xc:", "canvas:", "gradient:", "radial-gradient:", "solid:")):
        return create_canvas(tok, state)
    if tok == "null:":
        return Image(np.zeros((1, 1, 4), np.uint8))
    path = tok
    img = read_image(path)
    img.meta["path"] = path
    img.meta["filename"] = os.path.basename(path)
    img.meta["size"] = file_size(path)
    return img


def stack_apply(imgs, fn):
    """Apply fn to the last image in the stack.

    If a -region is pending (set by -region, not yet consumed), the
    operation is applied to the cropped sub-image only, then the full
    image is reassembled — matching IM's single-shot -region semantics.
    """
    if not imgs:
        msg = "no image on stack"
        raise MagickError(msg)
    state = getattr(stack_apply, "_state", None)
    if state is None:
        imgs[-1] = fn(imgs[-1])
        return
    if getattr(state, "region", None) and getattr(state, "pending_region", False):
        im = imgs[-1]
        cropped = region_crop(im, state)
        if cropped is None:
            imgs[-1] = fn(im)
        else:
            sub, (x, y) = cropped
            sub2 = fn(sub)
            full = im.arr.copy()
            # only the region rectangle is replaced
            full[y : y + sub2.h, x : x + sub2.w] = sub2.arr
            imgs[-1] = Image(full, im.meta)
        # single-shot: region consumed
        state.pending_region = False
        state.region = None
        return
    imgs[-1] = fn(imgs[-1])


def op_noop(imgs, st, state):
    return


def op_size(imgs, st, state):
    w, h = split_geom(st.next("-size WxH"))
    state.size = (w or 1, h or 1)


def op_quality(imgs, st, state):
    state.quality = int(parse_number(st.next("-quality")))


def op_depth(imgs, st, state):
    state.depth = int(parse_number(st.next("-depth")))


def op_compress(imgs, st, state):
    state.compress = st.next("-compress")


def op_background(imgs, st, state):
    state.background = parse_color(st.next("-background"))


def op_bordercolor(imgs, st, state):
    state.bordercolor = parse_color(st.next("-bordercolor"))


def op_mattecolor(imgs, st, state):
    state.mattecolor = parse_color(st.next("-mattecolor"))


def op_fill(imgs, st, state):
    state.fill = parse_color(st.next("-fill"))


def op_stroke(imgs, st, state):
    state.stroke = parse_color(st.next("-stroke"))


def op_strokewidth(imgs, st, state):
    state.strokewidth = parse_number(st.next("-strokewidth"))


def op_undercolor(imgs, st, state):
    state.undercolor = parse_color(st.next("-undercolor"))


def op_font(imgs, st, state):
    state.font = st.next("-font")


def op_pointsize(imgs, st, state):
    state.pointsize = parse_number(st.next("-pointsize"))


def op_gravity(imgs, st, state):
    state.gravity = str(st.next("-gravity")).strip().lower()


def op_compose(imgs, st, state):
    state.compose = parse_compose(st.next("-compose"))


def op_fuzz(imgs, st, state):
    v, pct = parse_value(st.next("-fuzz"))
    state.fuzz = quantize(v, pct)


def op_seed(imgs, st, state):
    state.seed = int(parse_number(st.next("-seed")))


def op_channel(imgs, st, state):
    spec = str(st.next("-channel")).strip().lower()
    key = {
        "r": "r",
        "red": "r",
        "g": "g",
        "green": "g",
        "b": "b",
        "blue": "b",
        "a": "a",
        "alpha": "a",
        "opacity": "a",
        "c": "c",
        "cyan": "c",
        "m": "m",
        "magenta": "m",
        "y": "y",
        "yellow": "y",
        "k": "k",
        "black": "k",
        "gray": "gray",
        "grey": "gray",
        "all": "all",
        "rgb": "rgb",
        "rgba": "rgba",
        "cmy": "cmy",
        "cmyk": "cmyk",
    }.get(spec)
    if key is None:
        msg = f"unknown channel spec {spec!r}"
        raise MagickError(msg)
    if key in {"all", "rgba"}:
        state.channels = {0, 1, 2, 3}
    elif key == "rgb":
        state.channels = {0, 1, 2}
    elif key == "cmy":
        state.channels = {0, 1, 2}
    elif key == "cmyk":
        state.channels = {0, 1, 2, 3}
    elif key == "gray":
        state.channel_gray = True
        state.channels = {0, 1, 2}
    else:
        state.channels = {"r": {0}, "g": {1}, "b": {2}, "a": {3}}[key]
    if key != "gray":
        state.channel_gray = False


def op_channel_reset(imgs, st, state):
    state.channels = {0, 1, 2}
    state.channel_gray = False


def op_resize(imgs, st, state):
    g = Geometry(st.next("-resize geometry"))
    stack_apply(imgs, lambda im: resize_image(im, g))


def op_scale(imgs, st, state):
    import cv2

    g = Geometry(st.next("-scale geometry"))

    def f(im):
        w, h = g.resize_size(im.w, im.h)
        if (w, h) == (im.w, im.h):
            return im
        arr = cv2.resize(im.arr, (w, h), interpolation=cv2.INTER_NEAREST if g.percent else cv2.INTER_AREA)
        return Image(arr, im.meta)

    stack_apply(imgs, f)


def op_sample(imgs, st, state):
    import numpy as np

    g = Geometry(st.next("-sample geometry"))

    def f(im):
        w, h = g.resize_size(im.w, im.h)
        arr = im.arr[:: max(1, im.h // h), :: max(1, im.w // w)][:h, :w]
        return Image(np.ascontiguousarray(arr), im.meta)

    stack_apply(imgs, f)


def op_thumbnail(imgs, st, state):
    g = Geometry(st.next("-thumbnail geometry"))
    stack_apply(imgs, lambda im: resize_image(im, g))


def op_crop(imgs, st, state):
    g = Geometry(st.next("-crop geometry"))
    stack_apply(imgs, lambda im: crop_image(im, g, state))


def op_crop_offset(imgs, st, state):
    # -crop WxH+X+Y is handled by Geometry; nothing extra
    op_crop(imgs, st, state)


def op_extent(imgs, st, state):
    g = Geometry(st.next("-extent geometry"))
    stack_apply(imgs, lambda im: extent_image(im, g, state))


def op_trim(imgs, st, state):
    stack_apply(imgs, lambda im: trim_image(im, state))


def op_repagen(imgs, st, state):
    op_noop(imgs, st, state)


def op_flip(imgs, st, state):
    import numpy as np

    stack_apply(imgs, lambda im: Image(np.flipud(im.arr), im.meta))


def op_flop(imgs, st, state):
    import numpy as np

    stack_apply(imgs, lambda im: Image(np.fliplr(im.arr), im.meta))


def op_flip_flop(imgs, st, state):
    pass


def op_rotate(imgs, st, state):
    deg = parse_number(st.next("-rotate degrees"))
    stack_apply(imgs, lambda im: rotate_image(im, deg, state))


def op_distort(imgs, st, state):
    method = st.next("-distort method")
    args = st.next("-distort args")
    if str(method).lower() in ("scale_rotate_translate", "srt", "rotation"):
        deg = float(str(args).split(",")[-1])
        stack_apply(imgs, lambda im: rotate_image(im, deg, state))
    elif str(method).lower() == "swirl":
        stack_apply(imgs, lambda im: swirl_image(im, float(args)))
    else:
        msg = f"unsupported -distort {method!r}"
        raise MagickError(msg)


def op_shear(imgs, st, state):
    spec = str(st.next("-shear geometry"))
    sx_s, sy_s = spec.split("x", 1) if "x" in spec else (spec, "0")
    sx = float(sx_s) if sx_s else 0.0
    sy = float(sy_s) if sy_s else 0.0
    stack_apply(imgs, lambda im: shear_image(im, sx, sy, state))


def op_swirl(imgs, st, state):
    deg = parse_number(st.next("-swirl degrees"))
    stack_apply(imgs, lambda im: swirl_image(im, deg))


def op_wave(imgs, st, state):
    rs = parse_radius_sigma(st.next("-wave geometry"))
    stack_apply(imgs, lambda im: wave_image(im, rs[0], rs[1], state))


def op_implode(imgs, st, state):
    amt = parse_number(st.next("-implode amount"))
    stack_apply(imgs, lambda im: implode_image(im, amt))


def op_spread(imgs, st, state):
    r = parse_number(st.next("-spread radius"))
    stack_apply(imgs, lambda im: spread_image(im, r, state.rng()))


def op_roll(imgs, st, state):
    spec = str(st.next("-roll geometry"))
    g = Geometry(spec)
    stack_apply(imgs, lambda im: roll_image(im, g.x, g.y))


def op_transpose(imgs, st, state):
    import numpy as np

    stack_apply(imgs, lambda im: Image(np.transpose(im.arr, (1, 0, 2)).copy(), im.meta))


def op_transverse(imgs, st, state):
    import numpy as np

    stack_apply(
        imgs,
        lambda im: Image(
            np.rot90(im.arr.T, 0)[::-1, ::-1] if False else np.transpose(im.arr[::-1], (1, 0, 2)).copy(), im.meta
        ),
    )


def op_blur(imgs, st, state):
    rs = parse_radius_sigma(st.next("-blur geometry"))
    stack_apply(imgs, lambda im: blur_image(im, *rs))


def op_gaussian_blur(imgs, st, state):
    rs = parse_radius_sigma(st.next("-gaussian-blur geometry"))
    stack_apply(imgs, lambda im: gaussian_blur_image(im, *rs))


def op_sharpen(imgs, st, state):
    rs = parse_radius_sigma(st.next("-sharpen geometry"))
    stack_apply(imgs, lambda im: sharpen_image(im, *rs))


def op_unsharp(imgs, st, state):
    rs = parse_radius_sigma(st.next("-unsharp geometry"))
    amt, thr = 1.0, 0.0
    spec = str(st.argv[st.i - 1])
    parts = spec.split("+")
    if len(parts) > 2:
        try:
            amt = float(parts[2])
            thr = float(parts[3]) if len(parts) > 3 else 0.0
        except ValueError:
            pass
    stack_apply(imgs, lambda im: unsharp_image(im, rs[0], rs[1], amt, thr))


def op_adaptive_blur(imgs, st, state):
    rs = parse_radius_sigma(st.next("-adaptive-blur geometry"))
    stack_apply(imgs, lambda im: adaptive_blur_image(im, *rs))


def op_emboss(imgs, st, state):
    tok = st.next("-emboss geometry")
    rs = parse_radius_sigma(tok) if "x" in str(tok) else (0.0, 0.0)
    stack_apply(imgs, lambda im: emboss_image(im, *rs))


def op_edge(imgs, st, state):
    if st.peek() is not None and _looks_geom(st.peek()):
        st.next("-edge radius")
    stack_apply(imgs, edge_image)


def _looks_geom(tok):
    return bool(tok) and re.match(r"^\d", str(tok)) and not os.path.exists(str(tok))


def op_charcoal(imgs, st, state):
    rs = parse_radius_sigma(st.next("-charcoal geometry"))
    stack_apply(imgs, lambda im: charcoal_image(im, *rs))


def op_despeckle(imgs, st, state):
    stack_apply(imgs, despeckle_image)


def op_enhance(imgs, st, state):
    stack_apply(imgs, enhance_image)


def op_reduce_noise(imgs, st, state):
    tok = st.peek()
    if tok is not None and _looks_geom(tok):
        st.next()
    stack_apply(imgs, lambda im: reduce_noise_image(im, state))


def op_median(imgs, st, state):
    op_reduce_noise(imgs, st, state)


def op_kuwahara(imgs, st, state):
    tok = st.peek()
    r = 3
    if tok is not None and _looks_geom(tok):
        r = int(float(st.next()))

    stack_apply(imgs, lambda im: kuwahara_image(im, r))


def op_canny(imgs, st, state):
    rs = parse_radius_sigma(st.next("-canny geometry"))
    stack_apply(imgs, lambda im: canny_image(im, *rs))


def op_convolve(imgs, st, state):
    spec = st.next("-convolve kernel")
    k = parse_kernel(spec)
    stack_apply(imgs, lambda im: convolve_image(im, k, state))


def op_morphology(imgs, st, state):
    method = st.next("-morphology method")
    kernel = st.next("-morphology kernel")
    it = 1
    parts = str(method).split(":")
    if len(parts) > 1:
        try:
            it = int(parts[1])
        except ValueError:
            it = 1
    k = parse_kernel(kernel)
    stack_apply(imgs, lambda im: morphology_op(im, k, method, state, it))


def op_morphology_convolve(imgs, st, state):
    op_morphology(imgs, st, state)


def op_negate(imgs, st, state):
    nxt = st.peek()
    only_alpha = False
    if nxt is not None and str(nxt).lower() in ("opacity", "alpha", "matte"):
        st.next()
        only_alpha = True
    stack_apply(imgs, lambda im: negate_image(im, state, only_alpha))


def op_modulate(imgs, st, state):
    spec = str(st.next("-modulate")).split("x")
    b = float(spec[0]) if spec[0] else 100.0
    s = float(spec[1]) if len(spec) > 1 and spec[1] else 100.0
    h = float(spec[2]) if len(spec) > 2 and spec[2] else 100.0
    stack_apply(imgs, lambda im: modulate_image(im, b, s, h))


def op_colorspace(imgs, st, state):
    target = st.next("-colorspace value")
    stack_apply(imgs, lambda im: colorspace_convert(im, target))


def op_grayspace(imgs, st, state):
    op_colorspace(imgs, st, state)


def op_level(imgs, st, state):
    spec = str(st.next("-level value"))
    parts = spec.split(",")
    if len(parts) == 1 and "%" in parts[0]:
        black, white = 0.0, float(parts[0].rstrip("%"))
    else:
        black = float(parts[0].rstrip("%"))
        white = float(parts[1].rstrip("%")) if len(parts) > 1 else 255.0
    gamma = float(parts[2]) if len(parts) > 2 and parts[2] else 1.0
    stack_apply(imgs, lambda im: level_image(im, black, white, gamma))


def op_level_colors(imgs, st, state):
    spec = st.next("-level-colors")
    parts = str(spec).split(",")
    black = parse_color(parts[0])
    white = parse_color(parts[1]) if len(parts) > 1 else None
    stack_apply(imgs, lambda im: level_colors(im, black, white, False))


def op_auto_level(imgs, st, state):
    stack_apply(imgs, auto_level)


def op_equalize(imgs, st, state):
    stack_apply(imgs, equalize_image)


def op_normalize(imgs, st, state):
    stack_apply(imgs, normalize_image)


def op_posterize(imgs, st, state):
    n = int(parse_number(st.next("-posterize levels")))
    stack_apply(imgs, lambda im: posterize_image(im, n))


def op_dither(imgs, st, state):
    method = st.next("-dither method")
    stack_apply(imgs, lambda im: ordered_dither_image(im, 2))


def op_ordered_dither(imgs, st, state):
    spec = st.next("-ordered-dither")
    n = 2
    m = re.match(r"^\d+", str(spec))
    if m:
        n = int(m.group())
    stack_apply(imgs, lambda im: ordered_dither_image(im, n))


def op_monochrome(imgs, st, state):
    stack_apply(imgs, monochrome_image)


def op_threshold(imgs, st, state):
    v, _pct = parse_value(st.next("-threshold"))
    stack_apply(imgs, lambda im: threshold_image(im, v, state))


def op_threshold_black(imgs, st, state):
    v, _pct = parse_value(st.next("-black-threshold"))
    stack_apply(imgs, lambda im: threshold_image(im, v, state, invert=False))


def op_solarize(imgs, st, state):
    v = st.next("-solarize")
    stack_apply(imgs, lambda im: solarize_image(im, v))


def op_negate_solarize(imgs, st, state):
    op_noop(imgs, st, state)


def op_tint(imgs, st, state):
    color = st.next("-tint")
    stack_apply(imgs, lambda im: tint_image(im, color))


def op_colorize(imgs, st, state):
    opacity = st.next("-colorize opacity")
    fill = st.next("-colorize color") if st.peek() and not str(st.peek()).startswith("-") else None
    stack_apply(imgs, lambda im: colorize_image(im, fill or "red", opacity))


def op_opaque(imgs, st, state):
    st.next("-opaque color")  # not used: fill state holds replacement
    stack_apply(
        imgs, lambda im: replace_color(im, st.argv[st.i - 1], state.fill if state.fill[3] else "white", True, state)
    )


def op_transparent(imgs, st, state):
    color = st.next("-transparent")
    stack_apply(imgs, lambda im: transparent_image(im, color, state))


def op_transparent_color(imgs, st, state):
    op_transparent(imgs, st, state)


def op_alpha(imgs, st, state):
    import numpy as np

    action = str(st.next("-alpha action")).strip().lower()
    if action in ("on", "set", "opaque"):
        stack_apply(imgs, lambda im: im.add_alpha(opaque=True))
    elif action == "off":
        stack_apply(imgs, lambda im: im.drop_alpha(state.background))
    elif action == "transparent":
        stack_apply(imgs, lambda im: im.add_alpha(opaque=False))
    elif action in ("extract", "copy"):
        stack_apply(imgs, lambda im: channel_image(im, "a"))
    elif action == "background":
        stack_apply(imgs, lambda im: im.drop_alpha(state.background))
    elif action == "shape":
        stack_apply(
            imgs,
            lambda im: Image(
                (
                    np.dstack([im.to_gray().arr, im.to_gray().arr, im.to_gray().arr])
                    if False
                    else np.repeat(channel_image(im, "a").arr, 3, axis=2)
                ),
                im.meta,
            ),
        )
    else:
        msg = f"unsupported -alpha {action!r}"
        raise MagickError(msg)


def op_chop(imgs, st, state):
    import numpy as np

    g = Geometry(st.next("-chop geometry"))

    def f(im):
        x, y = abs(g.x), abs(g.y)
        w, h = int(g.w or 0), int(g.h or 0)
        arr = im.arr.copy()
        if h:
            arr = np.delete(arr, slice(y, y + h), axis=0)
        if w:
            arr = np.delete(arr, slice(x, x + w), axis=1)
        return Image(arr, im.meta)

    stack_apply(imgs, f)


def op_shave(imgs, st, state):
    g = Geometry(st.next("-shave geometry"))

    def f(im):
        w, h = int(g.w or 0), int(g.h or 0)
        arr = im.arr
        if 2 * h >= im.h or 2 * w >= im.w:
            msg = "shave too big"
            raise MagickError(msg)
        return Image(arr[h : im.h - h, w : im.w - w].copy(), im.meta)

    stack_apply(imgs, f)


def op_border(imgs, st, state):
    g = Geometry(st.next("-border geometry"))
    stack_apply(imgs, lambda im: border_image(im, int(g.w or 0), int(g.h or 0), state.bordercolor, state))


def op_frame(imgs, st, state):
    g = Geometry(st.next("-frame geometry"))
    stack_apply(imgs, lambda im: frame_image(im, int(g.w or 0), int(g.h or 0), state))


def op_raise(imgs, st, state):
    g = Geometry(st.next("-raise geometry"))
    stack_apply(imgs, lambda im: raise_image(im, int(g.w or 0), int(g.h or 0), state))


def op_append(imgs, st, state):
    """-append (vertical) / +append (horizontal); optional h/v arg."""
    vertical = True  # -append stacks vertically
    tok = st.peek()
    if tok is not None and str(tok).lower() in ("h", "v"):
        st.next()
        vertical = str(tok).lower() == "v"
    imgs[:] = [append_images(imgs, state, vertical=vertical)]


def op_append_vertical(imgs, st, state):
    imgs[:] = [append_images(imgs, state, vertical=True)]


def op_append_horizontal(imgs, st, state):
    imgs[:] = [append_images(imgs, state, vertical=False)]


def op_coalesce(imgs, st, state):
    pass


def op_flatten(imgs, st, state):
    import numpy as np

    if not imgs:
        msg = "no images to flatten"
        raise MagickError(msg)
    base = Image(np.full((max(i.h for i in imgs), max(i.w for i in imgs), 4), state.background, np.uint8))
    for im in imgs:
        base = composite_images(base, im, "Over", state)
    imgs[:] = [base]


def op_mosaic(imgs, st, state):
    op_flatten(imgs, st, state)


def op_delete(imgs, st, state):
    idx = st.next("-delete index")
    try:
        i = int(idx)
        if -len(imgs) <= i < len(imgs):
            imgs.pop(i)
    except ValueError:
        pass


def op_fx(imgs, st, state):
    expr = st.next("-fx expression")
    stack_apply(imgs, lambda im: fx_eval(im, expr))


def op_evaluate(imgs, st, state):
    op = st.next("-evaluate operator")
    val = st.next("-evaluate value")
    stack_apply(imgs, lambda im: evaluate_op(im, op, val, state))


def op_evaluate_sequence(imgs, st, state):
    msg = "-evaluate-sequence not supported"
    raise MagickError(msg)


def op_function(imgs, st, state):
    msg = "-function not supported"
    raise MagickError(msg)


def op_noise(imgs, st, state):
    kind = st.next("-noise type")
    if str(kind).isdigit():
        stack_apply(imgs, lambda im: add_noise_image(im, "gaussian", None, state))
    else:
        stack_apply(imgs, lambda im: add_noise_image(im, kind, None, state))


def op_attenuate(imgs, st, state):
    st.next("-attenuate value")
    return


def op_separate(imgs, st, state):
    stack_apply(imgs, lambda im: separate_channel(im, state))


def op_separate_reset(imgs, st, state):
    op_separate(imgs, st, state)


def op_swizzle(imgs, st, state):
    spec = st.next("-swizzle")
    stack_apply(imgs, lambda im: swizzle_image(im, spec))


def op_channel_set(imgs, st, state):
    # deprecated -channel set form
    op_channel(imgs, st, state)


def op_label(imgs, st, state):
    state.label = st.next("-label")


def op_set(imgs, st, state):
    key = st.next("-set key")
    val = st.next("-set value")
    if imgs:
        imgs[-1].meta[str(key)] = str(val)


def op_comment(imgs, st, state):
    txt = st.next("-comment")
    if imgs:
        imgs[-1].meta["comment"] = str(txt)


def op_define(imgs, st, state):
    st.next("-define key")
    if st.peek() and not str(st.peek()).startswith("-"):
        st.next()


def op_region(imgs, st, state):
    """-region WxH+X+Y: scope the NEXT image op to a sub-area, then reset.

    Implemented by wrapping the stack_apply used by subsequent ops: we
    crop to the region, mark it, and the next operator auto-restores.
    """
    g = Geometry(st.next("-region geometry"))
    state.region = (g.x, g.y, int(g.w or 0), int(g.h or 0))
    if not imgs:
        return
    # remember which image the region applies to
    state.region_index = len(imgs) - 1
    state.pending_region = True


def op_draw(imgs, st, state):
    spec = str(st.next("-draw string")).strip()
    # tokenize: 'primitive arg,arg ...' possibly multiple per call
    for cmd in re.split(r"\s*;\s*", spec):
        cmd = cmd.strip()
        if not cmd:
            continue
        toks = re.split(r"\s+", cmd, 1)
        prim = toks[0].lower()
        if prim in (
            "rotate",
            "translate",
            "scale",
            "gravity",
            "fill",
            "stroke",
            "stroke-width",
            "opacity",
            "font",
            "font-size",
            "text-anchor",
        ):
            apply_draw_setting(prim, toks[1] if len(toks) > 1 else "", state)
            continue
        args = []
        if len(toks) > 1:
            for a in re.split(r"[,\s]+", toks[1].strip()):
                if a:
                    args.append(a)
        parsed = _coerce_draw_args(prim, args)
        stack_apply(imgs, lambda im, p=prim, a=parsed: draw_primitive(im, state, p, a))


def _coerce_draw_args(prim, args):
    if prim == "text":
        # 'x,y "text"' — the text is already split off; rejoin quoted parts
        return args
    out = []
    for a in args:
        try:
            out.append(int(a))
        except ValueError:
            try:
                out.append(float(a))
            except ValueError:
                out.append(a)
    return out


def apply_draw_setting(prim, val, state):
    if prim == "fill":
        state.fill = parse_color(val)
    elif prim == "stroke":
        state.stroke = parse_color(val)
    elif prim == "stroke-width":
        state.strokewidth = float(val or 1)
    elif prim == "gravity":
        state.gravity = str(val).lower()
    elif prim == "rotate":
        pass  # affine transforms in draw strings unsupported


def op_annotate(imgs, st, state):
    text = st.next("-annotate text")
    x = y = 0
    if st.peek() is not None and _looks_geom(st.peek()):
        g = Geometry(st.next())
        x, y = g.x, g.y
    stack_apply(imgs, lambda im: annotate_image(im, state, text, (x, y)))


def op_caption(imgs, st, state):
    msg = "-caption not supported"
    raise MagickError(msg)


def op_thickness(imgs, st, state):
    st.next("-thickness")
    return


def op_stroke_dash(imgs, st, state):
    st.next("-stroke-dasharray")
    return


def op_interpolative(imgs, st, state):
    st.next("-interpolative-resize")
    return


def op_interpolate(imgs, st, state):
    st.next("-interpolate")
    return


def op_filter(imgs, st, state):
    st.next("-filter")
    return


def op_sampling_factor(imgs, st, state):
    st.next("-sampling-factor")
    return


def op_density(imgs, st, state):
    st.next("-density")
    return


def op_units(imgs, st, state):
    st.next("-units")
    return


def op_strip(imgs, st, state):
    if imgs:
        imgs[-1].meta.pop("comment", None)


def op_trim_bench(imgs, st, state):
    op_trim(imgs, st, state)


def op_latLon_flat(imgs, st, state):
    msg = "unsupported option"
    raise MagickError(msg)


def op_version(imgs, st, state):
    print("magick-py 1.0.0 (ImageMagick-style emulation in Python; backends: cv2, skimage, PIL)")
    sys.exit(0)


def op_list(imgs, st, state):
    what = st.next("-list type")
    print(f"magick-py: no -list {what} support")
    return


def op_help(imgs, st, state):
    print(__doc__)
    return


def op_preview(imgs, st, state):
    msg = "-preview not supported"
    raise MagickError(msg)


def op_help2(imgs, st, state):
    op_help(imgs, st, state)


def op_write(imgs, st, state):
    path = st.next("-write filename")
    if imgs:
        write_image(path, imgs[-1], state)


def op_clone(imgs, st, state):
    if imgs:
        imgs.append(imgs[-1].clone())


def op_swap(imgs, st, state):
    if len(imgs) >= 2:
        imgs[-1], imgs[-2] = imgs[-2], imgs[-1]


def op_duplicate(imgs, st, state):
    idx = st.next("-duplicate index")
    if imgs:
        imgs.append(imgs[-1].clone())


def op_delete_last(imgs, st, state):
    if imgs:
        imgs.pop()


def op_reverse(imgs, st, state):
    imgs.reverse()


def op_hald_clut(imgs, st, state):
    msg = "-hald-clut not supported"
    raise MagickError(msg)


def op_pingeof(imgs, st, state):
    return


# ------------------------------------------------------- option registry

OPTION_TABLE = {}


def _reg(name, fn):
    OPTION_TABLE[_norm_opt(name)] = fn


for _n, _f in [
    ("-size", op_size),
    ("-quality", op_quality),
    ("-depth", op_depth),
    ("-compress", op_compress),
    ("-background", op_background),
    ("-bordercolor", op_bordercolor),
    ("-mattecolor", op_mattecolor),
    ("-fill", op_fill),
    ("-stroke", op_stroke),
    ("-strokewidth", op_strokewidth),
    ("-undercolor", op_undercolor),
    ("-font", op_font),
    ("-pointsize", op_pointsize),
    ("-gravity", op_gravity),
    ("-compose", op_compose),
    ("-fuzz", op_fuzz),
    ("-seed", op_seed),
    ("-channel", op_channel),
    ("-resize", op_resize),
    ("-scale", op_scale),
    ("-sample", op_sample),
    ("-thumbnail", op_thumbnail),
    ("-crop", op_crop),
    ("-extent", op_extent),
    ("-trim", op_trim),
    ("-flip", op_flip),
    ("-flop", op_flop),
    ("-rotate", op_rotate),
    ("-distort", op_distort),
    ("-shear", op_shear),
    ("-swirl", op_swirl),
    ("-wave", op_wave),
    ("-implode", op_implode),
    ("-spread", op_spread),
    ("-roll", op_roll),
    ("-transpose", op_transpose),
    ("-transverse", op_transverse),
    ("-blur", op_blur),
    ("-gaussian-blur", op_gaussian_blur),
    ("-sharpen", op_sharpen),
    ("-unsharp", op_unsharp),
    ("-adaptive-blur", op_adaptive_blur),
    ("-adaptive-sharpen", op_adaptive_blur),
    ("-emboss", op_emboss),
    ("-edge", op_edge),
    ("-charcoal", op_charcoal),
    ("-despeckle", op_despeckle),
    ("-enhance", op_enhance),
    ("-reduce-noise", op_reduce_noise),
    ("-median", op_median),
    ("-kuwahara", op_kuwahara),
    ("-canny", op_canny),
    ("-convolve", op_convolve),
    ("-morphology", op_morphology),
    ("-negate", op_negate),
    ("-modulate", op_modulate),
    ("-colorspace", op_colorspace),
    ("-grayscale", op_colorspace),
    ("-level", op_level),
    ("-level-colors", op_level_colors),
    ("-auto-level", op_auto_level),
    ("-equalize", op_equalize),
    ("-normalize", op_normalize),
    ("-posterize", op_posterize),
    ("-dither", op_dither),
    ("-ordered-dither", op_ordered_dither),
    ("-monochrome", op_monochrome),
    ("-threshold", op_threshold),
    ("-black-threshold", op_threshold_black),
    ("-solarize", op_solarize),
    ("-tint", op_tint),
    ("-colorize", op_colorize),
    ("-opaque", op_opaque),
    ("-transparent", op_transparent),
    ("-alpha", op_alpha),
    ("-chop", op_chop),
    ("-shave", op_shave),
    ("-border", op_border),
    ("-frame", op_frame),
    ("-raise", op_raise),
    ("-append", op_append),
    ("+append", op_append_horizontal),
    ("-append-vertical", op_append_vertical),
    ("-coalesce", op_coalesce),
    ("-flatten", op_flatten),
    ("-mosaic", op_mosaic),
    ("-delete", op_delete),
    ("-fx", op_fx),
    ("-evaluate", op_evaluate),
    ("-noise", op_noise),
    ("-attenuate", op_attenuate),
    ("-separate", op_separate),
    ("-swizzle", op_swizzle),
    ("-label", op_label),
    ("-set", op_set),
    ("-comment", op_comment),
    ("-define", op_define),
    ("-region", op_region),
    ("-draw", op_draw),
    ("-annotate", op_annotate),
    ("-strip", op_strip),
    ("-write", op_write),
    ("-clone", op_clone),
    ("-swap", op_swap),
    ("-duplicate", op_duplicate),
    ("-reverse", op_reverse),
    ("-version", op_version),
    ("-list", op_list),
    ("-help", op_help),
    ("-density", op_density),
    ("-units", op_units),
    ("-interpolate", op_interpolate),
    ("-filter", op_filter),
    ("-sampling-factor", op_sampling_factor),
    ("-thickness", op_thickness),
    ("-stroke-dasharray", op_stroke_dash),
    ("-repager", op_repagen),
    ("-repage", op_repagen),
    ("-ping", op_pingeof),
]:
    _reg(_n, _f)


# ------------------------------------------------------------ entrypoints


def cmd_convert(argv):
    """magick|convert inputs... [options] output"""
    state = CLIState()
    if not argv:
        msg = "usage: convert input [options] output"
        raise MagickError(msg, "usage")
    out_path = argv[-1]
    if out_path.startswith("-") or out_path in ("(", ")"):
        msg = "missing output file"
        raise MagickError(msg, "usage")
    src = argv[:-1]
    imgs = []
    apply_options(imgs, src, state)
    if not imgs:
        # output-only form: create from xc:/gradient: canvas
        imgs = [create_canvas("xc:white", state)] if state.size else []
    if not imgs:
        msg = "no input image"
        raise MagickError(msg, "usage")
    if len(imgs) > 1:
        imgs = [append_images(imgs, state, vertical=True)]
    write_image(out_path, imgs[0], state)
    return 0


def cmd_identify(argv):
    """identify [-format FMT] [-verbose] file(s)"""
    state = CLIState()
    fmt = None
    verbose = False
    files = []
    i = 0
    while i < len(argv):
        a = argv[i]
        la = a.lower() if isinstance(a, str) else ""
        if la in ("-format", "-format:"):
            fmt = argv[i + 1] if i + 1 < len(argv) else None
            i += 2
            continue
        if la == "-verbose":
            verbose = True
            i += 1
            continue
        if la == "-ping":
            i += 1
            continue
        if la.startswith("-"):
            # unknown identify option — skip gracefully
            i += 1
            continue
        files.append(a)
        i += 1
    if not files:
        msg = "usage: identify file..."
        raise MagickError(msg, "usage")
    for path in files:
        img = read_image(path)
        img.meta["path"] = path
        img.meta["filename"] = os.path.basename(path)
        img.meta["size"] = file_size(path)
        if fmt:
            print(format_identify(img, fmt))
        elif verbose:
            print(f"Image: {path}")
            print(f"  Format: {img.meta.get('format', 'UNKNOWN')}")
            print(f"  Geometry: {img.w}x{img.h}+0+0")
            print(f"  Depth: 8 bits")
            print(f"  Colors: {unique_colors(img)}")
            for name, st in image_stats(img):
                print(f"  Statistics ({name}):")
                print(f"    min: {st.min:.0f}  max: {st.max:.0f}  mean: {st.mean:.3f}  std: {st.std:.3f}")
        else:
            fmt0 = img.meta.get("format", "")
            print(f"{path} {fmt0} {img.w}x{img.h} {'srgb' if img.c >= 3 else 'gray'} 8-bit")
    return 0


def cmd_mogrify(argv):
    """mogrify [options] files... (in place)

    Splitting options from files: a token is an option when it starts
    with '-'/'+' AND is a known option (or an unknown one, which we skip
    with a warning).  Options consume their arguments greedily; we run a
    dry probe pass over a throwaway single dummy image to count them.
    """
    import numpy as np

    state = CLIState()
    files = []
    opt_args = []
    dummy = Image(np.zeros((1, 1, 3), np.uint8))
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith(("-", "+")):
            opt_args.append(a)
            handler = OPTION_TABLE.get(_norm_opt(a))
            if handler:
                # dry run to count consumed tokens
                probe_imgs = [dummy.clone()]
                st = ArgStream(argv[i + 1 :])
                try:
                    handler(probe_imgs, st, state)
                    n = st.i
                except MagickError:
                    n = st.i
                except Exception:
                    n = 0
                opt_args.extend(argv[i + 1 : i + 1 + n])
                i += 1 + n
                continue
            i += 1
            continue
        files.append(a)
        i += 1
    if not files:
        msg = "usage: mogrify [options] file..."
        raise MagickError(msg, "usage")
    for path in files:
        imgs = [read_image(path)]
        imgs[0].meta["path"] = path
        imgs[0].meta["filename"] = os.path.basename(path)
        apply_options(imgs, opt_args, state)
        out = (state.monopath and os.path.join(state.monopath, os.path.basename(path))) or path
        write_image(out, imgs[0], state)
    return 0


def cmd_composite(argv):
    """composite [options] overlay base output"""
    state = CLIState()
    files = []
    opts = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("-"):
            if a == "-watermark":
                opts.append(("-watermark", argv[i + 1]))
                i += 2
                continue
            opts.append((a, argv[i + 1] if i + 1 < len(argv) else None))
            i += 2 if a in ("-gravity", "-compose", "-geometry", "-watermark") else 1
            continue
        files.append(a)
        i += 1
    if len(files) < 3:
        msg = "usage: composite [options] overlay base output"
        raise MagickError(msg, "usage")
    overlay, base, out = files[0], files[1], files[-1]
    ov = read_image(overlay)
    ba = read_image(base)
    op = "Over"
    geom = None
    for k, v in opts:
        if k == "-compose":
            op = parse_compose(v)
        elif k == "-gravity":
            state.gravity = str(v).lower()
        elif k == "-geometry":
            geom = Geometry(v)
    result = composite_images(ba, ov, op, state, geom)
    write_image(out, result, state)
    return 0


def cmd_montage(argv):
    """montage inputs... [-tile WxH] [-geometry G] output"""
    state = CLIState()
    inputs = []
    out = None
    i = 0
    while i < len(argv):
        a = argv[i]
        la = a.lower()
        if la == "-tile":
            state.tile = argv[i + 1]
            i += 2
            continue
        if la in ("-geometry", "-geometry:"):
            state.montage_geometry = Geometry(argv[i + 1])
            i += 2
            continue
        if la == "-mode":
            state.montage_mode = argv[i + 1]
            i += 2
            continue
        if la == "-label":
            state.montage_label = argv[i + 1]
            i += 2
            continue
        if la in ("-shadow", "-frame", "-tile", "-mode"):
            if la == "-shadow":
                state.montage_shadow = True
            i += 1
            continue
        if a.startswith("-"):
            i += 1
            continue
        if out is None and a == argv[-1]:
            out = a
            i += 1
            continue
        inputs.append(a)
        i += 1
    if not inputs or out is None:
        msg = "usage: montage input... [-tile WxH] output"
        raise MagickError(msg, "usage")
    imgs = [read_image(p) for p in inputs]
    res = montage_images(imgs, state)
    write_image(out, res, state)
    return 0


def montage_images(imgs, state):
    """Tile images on a grid per -tile WxH and -geometry."""
    import numpy as np

    tile = str(state.tile or "1x").lower()
    parts = tile.split("x")
    cols = int(parts[0]) if parts[0] else 1
    rows = int(parts[1]) if len(parts) > 1 and parts[1] else 0
    g = state.montage_geometry
    cell_w, cell_h = (None, None)
    pad = 0
    if g:
        cell_w, cell_h = int(g.w or 0), int(g.h or 0)
        pad = max(abs(g.x), abs(g.y)) if (g.x or g.y) else 0
    # normalize cell sizes
    tiles = []
    for im in imgs:
        if cell_w and cell_h:
            gg = Geometry(f"{cell_w - 2 * pad}x{cell_h - 2 * pad}")
            im = resize_image(im, gg)
        elif cell_w:
            im = resize_image(im, Geometry(f"{cell_w}x"))
        tiles.append(im.to_rgba())
    th = max(t.h for t in tiles)
    tw = max(t.w for t in tiles)
    if cols <= 0:
        cols = 1
    n = len(tiles)
    if rows <= 0:
        rows = math.ceil(n / cols)
    W = cols * (tw + 2 * pad) + 2 * pad
    H = rows * (th + 2 * pad) + 2 * pad
    canvas = np.full((H, W, 4), state.background, np.uint8)
    for idx, t in enumerate(tiles):
        r, c = divmod(idx, cols)
        y = pad + r * (th + 2 * pad)
        x = pad + c * (tw + 2 * pad)
        # center tile in its cell
        cx = x + (tw - t.w) // 2
        cy = y + (th - t.h) // 2
        if state.montage_shadow:
            sh = np.zeros((t.h + 2, t.w + 2, 4), np.uint8)
            sh[:] = (0, 0, 0, 90)
            canvas[cy + 2 : cy + t.h + 2, cx + 2 : cx + t.w + 2] = sh[: t.h, : t.w]
        canvas[cy : cy + t.h, cx : cx + t.w] = t.arr
    return Image(canvas)


def cmd_compare(argv):
    """compare [-metric M] A B [diff]"""
    import numpy as np

    metric = "RMSE"
    files = []
    i = 0
    write_diff = False
    while i < len(argv):
        a = argv[i]
        la = a.lower()
        if la in ("-metric", "-metric:"):
            metric = argv[i + 1]
            i += 2
            continue
        if la == "-fuzz":
            i += 2
            continue
        if la == "-write":
            write_diff = True
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        files.append(a)
        i += 1
    if len(files) < 2:
        msg = "usage: compare [-metric M] A B [diff]"
        raise MagickError(msg, "usage")
    a = read_image(files[0])
    b = read_image(files[1])
    diff_path = files[2] if len(files) > 2 else None
    val, text, _ = compare_images(a, b, metric)
    if diff_path:
        # normalize sizes for the visualization
        if (a.w, a.h) != (b.w, b.h):
            b = resize_image(b, Geometry(f"{a.w}x{a.h}!"))
        d = np.abs(a.arr.astype(int) - b.arr.astype(int)) * 10
        write_image(diff_path, Image(clamp_u8(d)), CLIState())
    print(text)
    if metric.upper() in ("AE", "PAE"):
        return 0 if val == 0 else 1
    return 0 if val == 0 else 1


COMMANDS = {
    "magick": cmd_convert,
    "convert": cmd_convert,
    "identify": cmd_identify,
    "mogrify": cmd_mogrify,
    "montage": cmd_montage,
    "composite": cmd_composite,
    "compare": cmd_compare,
}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(__doc__)
        return 1
    cmd = argv[0].lower()
    if cmd in ("-version", "--version"):
        print("magick-py 1.0.0")
        return 0
    if cmd in ("-help", "--help", "-h"):
        print(__doc__)
        return 0
    if cmd not in COMMANDS:
        # treat as: magick-py.py <input...> output (convert shorthand)
        return cmd_convert(argv)
    try:
        return COMMANDS[cmd](argv[1:])
    except MagickError as e:
        sys.stderr.write(f"magick-py: {e}\n")
        return ERROR_CODES.get(e.kind, 2)


if __name__ == "__main__":
    sys.exit(main())
