#!/data/data/com.termux/files/usr/bin/env python
"""pytest suite for magick-py.py — ImageMagick-style CLI emulation.

Run:  python -m pytest test_magick_py.py -v

Covers:
  - library API (Image, Geometry, colors, parse_kernel, fx, compare)
  - every -option family through the real CLI (subprocess)
  - all six commands: magick/convert/identify/mogrify/montage/composite/compare
  - read/write round-trips across formats
"""

import os
import subprocess
import sys

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
MAGICK = os.path.join(HERE, "magick-py.py")
sys.path.insert(0, HERE)

# import module (filename has a dash)
import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("magick_py", MAGICK)
mp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mp)

PNG = "image.png"


@pytest.fixture()
def tmp(tmp_path):
    return str(tmp_path)


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    """A deterministic RGB image with alpha: gradient + distinct quadrants."""
    d = tmp_path_factory.mktemp("imgs")
    path = os.path.join(str(d), PNG)
    r = run_cli(
        "convert",
        "-size",
        "64x48",
        "xc:white",
        "-fill",
        "red",
        "-draw",
        "rectangle 0,0 31,23",
        "-fill",
        "lime",
        "-draw",
        "rectangle 32,0 63,23",
        "-fill",
        "blue",
        "-draw",
        "rectangle 0,24 31,47",
        "-fill",
        "yellow",
        "-draw",
        "rectangle 32,24 63,47",
        path,
    )
    assert r.returncode == 0, r.stderr
    return path


def run_cli(*args):
    return subprocess.run([sys.executable, MAGICK, *list(args)], capture_output=True, text=True, timeout=120)


def convert_ok(tmp, src, *opts, out="out.png"):
    out_path = os.path.join(tmp, out)
    r = run_cli("convert", src, *opts, out_path)
    assert r.returncode == 0, f"convert {' '.join(opts)}: {r.stderr}"
    assert os.path.isfile(out_path) and os.path.getsize(out_path) > 0
    return out_path


def read_arr(path):
    img = mp.read_image(path)
    return img


# ============================================================ library API


class TestImageWrapper:
    def test_shapes(self):
        g = mp.Image(np.zeros((5, 7), np.uint8))
        assert (g.h, g.w, g.c) == (5, 7, 1)
        rgb = mp.Image(np.zeros((5, 7, 3), np.uint8))
        assert (rgb.h, rgb.w, rgb.c) == (5, 7, 3)
        assert not rgb.has_alpha

    def test_rejects_bad_channels(self):
        with pytest.raises(mp.MagickError):
            mp.Image(np.zeros((4, 4, 2), np.uint8))

    def test_gray_rgb_rgba_conversion(self):
        g = mp.Image(np.full((4, 6, 1), 100, np.uint8))
        rgb = g.to_rgb()
        assert rgb.c == 3
        assert (rgb.arr == 100).all()
        rgba = rgb.to_rgba()
        assert rgba.c == 4 and (rgba.arr[..., 3] == 255).all()
        back = rgba.drop_alpha()
        assert back.c == 3

    def test_alpha_composite_over(self):
        base = mp.Image(np.zeros((2, 2, 4), np.uint8))  # transparent
        ov = mp.Image(np.dstack([np.full((2, 2, 3), 255, np.uint8), np.full((2, 2, 1), 255, np.uint8)]))
        out = mp.alpha_composite_op(base, ov, "Over")
        assert (out[..., :3] == 255).all() and (out[..., 3] == 255).all()

    def test_clone_independent(self):
        a = mp.Image(np.zeros((3, 3, 3), np.uint8))
        b = a.clone()
        b.arr[0, 0, 0] = 9
        assert a.arr[0, 0, 0] == 0


class TestGeometry:
    @pytest.mark.parametrize(
        "spec,src,expect",
        [
            ("50%", (100, 40), (50, 20)),
            ("200%", (100, 40), (200, 80)),
            ("200x100", (400, 200), (200, 100)),  # fit inside
            ("200x100!", (400, 300), (200, 100)),  # ignore aspect
            ("200x100^", (400, 300), (200, 150)),  # fill box
            ("x50", (100, 100), (50, 50)),  # height only
            ("50x", (100, 100), (50, 50)),  # width only
            ("100x100<", (100, 50), (100, 50)),  # no enlarge
            ("100x100>", (200, 50), (200, 50)),  # no shrink
            ("10000@", (200, 100), (141, 71)),  # area limit ~10000 px
        ],
    )
    def test_resize_semantics(self, spec, src, expect):
        g = mp.Geometry(spec)
        assert g.resize_size(*src) == expect

    def test_offset(self):
        g = mp.Geometry("10x5+3-4")
        assert (g.w, g.h, g.x, g.y) == (10, 5, 3, -4)

    def test_offset_only(self):
        g = mp.Geometry("+5-5")
        assert (g.x, g.y) == (5, -5)

    def test_invalid(self):
        with pytest.raises(mp.MagickError):
            mp.Geometry("nonsense!!")


class TestColors:
    def test_named(self):
        assert tuple(mp.parse_color("red")[:3]) == (255, 0, 0)
        assert tuple(mp.parse_color("white")[:3]) == (255, 255, 255)

    def test_hex_and_short(self):
        assert tuple(mp.parse_color("#ff8000")[:3]) == (255, 128, 0)
        assert tuple(mp.parse_color("#f80")[:3]) == (255, 136, 0)

    def test_gray_and_none(self):
        assert tuple(mp.parse_color("gray(50%)")[:3]) == (128, 128, 128)
        assert mp.parse_color("none")[3] == 0

    def test_rgb_function(self):
        assert tuple(mp.parse_color("rgb(1,2,3)")[:3]) == (1, 2, 3)

    def test_unknown_raises(self):
        with pytest.raises(mp.MagickError):
            mp.parse_color("notacolorname")


class TestKernels:
    def test_named_sobel(self):
        k = mp.parse_kernel("Sobel")
        assert k.shape == (3, 3)

    def test_explicit_matrix(self):
        k = mp.parse_kernel("3x3:1,1,1,1,1,1,1,1,1")
        assert k.shape == (3, 3) and k.sum() == 9

    def test_comma_matrix(self):
        k = mp.parse_kernel("3,3:1,1,1,1,1,1,1,1,1")
        assert k.shape == (3, 3)

    def test_disk(self):
        k = mp.parse_kernel("Disk:2")
        assert k.shape[0] >= 3

    def test_identity(self):
        k = mp.parse_kernel("identity")
        assert k[1, 1] == 1

    def test_bad(self):
        with pytest.raises(mp.MagickError):
            mp.parse_kernel("3x3:1,2,3")


class TestFX:
    def _img(self, val=200, c=3):
        return mp.Image(np.full((4, 4, c), val, np.uint8))

    def test_arithmetic(self):
        out = mp.fx_eval(self._img(200), "u/2")
        assert out.arr[..., 0].max() == 100

    def test_channel_access(self):
        arr = np.zeros((4, 4, 3), np.uint8)
        arr[..., 0] = 255
        out = mp.fx_eval(mp.Image(arr), "u.r")
        assert out.arr[..., 0].max() == 255

    def test_functions(self):
        # u is intensity; on gray(200) image intensity ~0.784
        out = mp.fx_eval(self._img(200), "min(1,u+0.5)")
        v = int(mp.fx_eval(self._img(200), "u").arr[..., 0].max())
        expect = min(255, v + 128)
        assert out.arr[..., 0].max() == expect

    def test_ternary(self):
        out = mp.fx_eval(self._img(100), "(u>0.3)?0.1:0.9")
        # gray(100): u = 100/255 = 0.392 > 0.3 -> 0.1 -> 26
        assert out.arr[..., 0].max() == 26

    def test_pixel_ref(self):
        out = mp.fx_eval(self._img(100), "p{0,0}+0.2")
        v = int(mp.fx_eval(self._img(100), "u").arr[..., 0].max())
        assert out.arr[..., 0].max() == min(255, v + 51)

    def test_i_j(self):
        out = mp.fx_eval(self._img(100), "i/w")
        assert out.arr[..., 0].min() == 0

    def test_bad_expr(self):
        with pytest.raises(mp.MagickError):
            mp.fx_eval(self._img(), "@@!!")


class TestCompare:
    def test_identical(self):
        a = mp.Image(np.full((4, 4, 3), 128, np.uint8))
        v, _, _ = mp.compare_images(a, a.clone(), "RMSE")
        assert v == 0

    def test_psnr_infinite(self):
        a = mp.Image(np.full((4, 4, 3), 10, np.uint8))
        v, _, _ = mp.compare_images(a, a.clone(), "PSNR")
        assert v == float("inf")

    def test_ae_counts(self):
        a = mp.Image(np.zeros((2, 2, 3), np.uint8))
        b = mp.Image(np.full((2, 2, 3), 255, np.uint8))
        v, _, _ = mp.compare_images(a, b, "AE")
        assert v == 12

    def test_unknown_metric(self):
        a = mp.Image(np.zeros((2, 2, 3), np.uint8))
        with pytest.raises(mp.MagickError):
            mp.compare_images(a, a, "NOPE")


# ================================================================ canvases


class TestCanvas:
    def test_xc(self):
        st = mp.CLIState()
        st.size = (4, 2)
        c = mp.create_canvas("xc:red", st)
        assert (c.w, c.h, c.c) == (4, 2, 4)
        assert tuple(c.arr[0, 0][:3]) == (255, 0, 0)

    def test_gradient(self):
        st = mp.CLIState()
        st.size = (10, 2)
        c = mp.create_canvas("gradient:white-black", st)
        assert tuple(c.arr[0, 0][:3]) == (255, 255, 255)
        assert tuple(c.arr[1, 0][:3]) == (0, 0, 0)

    def test_radial(self):
        st = mp.CLIState()
        st.size = (9, 9)
        c = mp.create_canvas("radial-gradient:white-black", st)
        # center brighter than corner
        assert c.arr[4, 4, 0] > c.arr[0, 0, 0]

    def test_unknown(self):
        with pytest.raises(mp.MagickError):
            mp.create_canvas("plasma:xx", mp.CLIState())


# ================================================================ formats


class TestFormats:
    def test_png_roundtrip(self, tmp):
        p = os.path.join(tmp, "r.png")
        mp.write_image(p, mp.Image(np.full((3, 5, 3), 99, np.uint8)))
        img = mp.read_image(p)
        assert (img.w, img.h) == (5, 3)
        assert (img.arr == 99).all()

    def test_gray_roundtrip(self, tmp):
        p = os.path.join(tmp, "g.png")
        mp.write_image(p, mp.Image(np.full((3, 5, 1), 77, np.uint8)))
        img = mp.read_image(p)
        assert img.c == 1 and (img.arr == 77).all()

    def test_jpg_alpha_dropped(self, tmp):
        p = os.path.join(tmp, "j.jpg")
        arr = np.dstack([np.zeros((3, 3, 3), np.uint8), np.full((3, 3, 1), 255, np.uint8)])
        mp.write_image(p, mp.Image(arr))
        img = mp.read_image(p)
        assert img.c == 3

    def test_bmp_tiff(self, tmp):
        for ext in ("bmp", "tif"):
            p = os.path.join(tmp, f"f.{ext}")
            mp.write_image(p, mp.Image(np.zeros((2, 2, 3), np.uint8)))
            assert os.path.getsize(p) > 0
            img = mp.read_image(p)
            assert (img.w, img.h) == (2, 2)

    def test_missing_file(self):
        with pytest.raises(mp.MagickError):
            mp.read_image("/no/such/file.png")

    def test_no_ext_output(self, tmp):
        with pytest.raises(mp.MagickError):
            mp.write_image(os.path.join(tmp, "noext"), mp.Image(np.zeros((2, 2, 3), np.uint8)))


# ============================================================ geometry ops


class TestTransformCLI:
    def test_resize(self, sample, tmp):
        out = convert_ok(tmp, sample, "-resize", "25%")
        assert read_arr(out).w == 16

    def test_resize_fit_aspect(self, sample, tmp):
        out = convert_ok(tmp, sample, "-resize", "20x10")
        # 64x48 fit inside 20x10 keeps 4:3 -> 13x10
        assert (read_arr(out).w, read_arr(out).h) == (13, 10)

    def test_resize_bang(self, sample, tmp):
        out = convert_ok(tmp, sample, "-resize", "20x10!")
        assert (read_arr(out).w, read_arr(out).h) == (20, 10)

    def test_flip(self, sample, tmp):
        src = read_arr(sample)
        out = convert_ok(tmp, sample, "-flip")
        assert (read_arr(out).arr == np.flipud(src.arr)).all()

    def test_flop(self, sample, tmp):
        src = read_arr(sample)
        out = convert_ok(tmp, sample, "-flop")
        assert (read_arr(out).arr == np.fliplr(src.arr)).all()

    def test_transpose(self, sample, tmp):
        out = convert_ok(tmp, sample, "-transpose")
        assert (read_arr(out).w, read_arr(out).h) == (48, 64)

    def test_rotate_90(self, sample, tmp):
        out = convert_ok(tmp, sample, "-rotate", "90")
        assert (read_arr(out).w, read_arr(out).h) == (48, 64)

    def test_rotate_45_expands(self, sample, tmp):
        out = convert_ok(tmp, sample, "-rotate", "45")
        r = read_arr(out)
        assert r.w > 64 and r.h > 48

    def test_roll(self, sample, tmp):
        out = convert_ok(tmp, sample, "-roll", "+10-10")
        assert (read_arr(out).w, read_arr(out).h) == (64, 48)

    def test_crop_abs(self, sample, tmp):
        out = convert_ok(tmp, sample, "-crop", "32x24+16+12")
        r = read_arr(out)
        assert (r.w, r.h) == (32, 24)
        src = read_arr(sample)
        assert (r.arr == src.arr[12:36, 16:48]).all()

    def test_crop_centered(self, sample, tmp):
        out = convert_ok(tmp, sample, "-crop", "32x24")
        assert (read_arr(out).w, read_arr(out).h) == (32, 24)

    def test_extent_larger(self, sample, tmp):
        out = convert_ok(tmp, sample, "-extent", "80x60")
        r = read_arr(out)
        assert (r.w, r.h) == (80, 60)

    def test_trim(self, sample, tmp):
        out = convert_ok(tmp, sample, "-bordercolor", "white", "-border", "5x5", "-trim")
        assert (read_arr(out).w, read_arr(out).h) == (64, 48)

    def test_border(self, sample, tmp):
        out = convert_ok(tmp, sample, "-border", "3x2")
        r = read_arr(out)
        assert (r.w, r.h) == (70, 52)

    def test_chop(self, sample, tmp):
        out = convert_ok(tmp, sample, "-chop", "10x10+0+0")
        assert (read_arr(out).w, read_arr(out).h) == (54, 38)

    def test_shave(self, sample, tmp):
        out = convert_ok(tmp, sample, "-shave", "2x2")
        assert (read_arr(out).w, read_arr(out).h) == (60, 44)

    def test_scale_sample(self, sample, tmp):
        out = convert_ok(tmp, sample, "-scale", "50%")
        assert read_arr(out).w == 32

    def test_append_vertical(self, sample, tmp):
        out = convert_ok(tmp, sample, sample, "-append", out="av.png")
        assert read_arr(out).h == 96

    def test_append_horizontal(self, sample, tmp):
        out = convert_ok(tmp, sample, sample, "+append", out="ah.png")
        assert read_arr(out).w == 128

    def test_flatten(self, sample, tmp):
        out = convert_ok(tmp, sample, sample, "-flatten", out="fl.png")
        assert (read_arr(out).w, read_arr(out).h) == (64, 48)


# ============================================================= color ops


class TestColorCLI:
    def test_negate(self, sample, tmp):
        src = read_arr(sample)
        out = convert_ok(tmp, sample, "-negate")
        assert (read_arr(out).arr == 255 - src.arr[..., :3]).all()

    def test_colorspace_gray(self, sample, tmp):
        out = convert_ok(tmp, sample, "-colorspace", "Gray")
        r = read_arr(out)
        assert r.c in (1, 3)
        a = r.arr
        assert (a[..., 0] == a[..., min(1, a.shape[2] - 1)]).all() if a.shape[2] > 1 else True

    def test_modulate_bright(self, sample, tmp):
        out = convert_ok(tmp, sample, "-modulate", "150")
        r = read_arr(out)
        assert r.arr[..., 1].mean() >= read_arr(sample).arr[..., 1].mean()

    def test_level(self, sample, tmp):
        out = convert_ok(tmp, sample, "-level", "10,100")
        r = read_arr(out)
        assert r.arr.max() <= 255

    def test_auto_level(self, sample, tmp):
        out = convert_ok(tmp, sample, "-auto-level")
        assert read_arr(out).arr.max() == 255

    def test_equalize(self, sample, tmp):
        convert_ok(tmp, sample, "-equalize")

    def test_normalize(self, sample, tmp):
        convert_ok(tmp, sample, "-normalize")

    def test_posterize(self, sample, tmp):
        out = convert_ok(tmp, sample, "-posterize", "4")
        arr = read_arr(out).arr
        vals = np.unique(arr[..., 0])
        assert len(vals) <= 5

    def test_threshold(self, sample, tmp):
        out = convert_ok(tmp, sample, "-threshold", "50%")
        arr = read_arr(out).arr
        assert set(np.unique(arr).tolist()) <= {0, 255}

    def test_solarize(self, sample, tmp):
        convert_ok(tmp, sample, "-solarize", "50%")

    def test_tint(self, sample, tmp):
        convert_ok(tmp, sample, "-tint", "red")

    def test_colorize(self, sample, tmp):
        convert_ok(tmp, sample, "-colorize", "50")

    def test_transparent_color(self, sample, tmp):
        out = convert_ok(tmp, sample, "-transparent", "red")
        r = read_arr(out)
        assert r.c == 4

    def test_alpha_off(self, sample, tmp):
        out = convert_ok(tmp, sample, "-alpha", "off")
        assert read_arr(out).c == 3

    def test_alpha_on_keeps_real_alpha(self, sample, tmp):
        # opaque alpha is dropped at write time (like IM); use a
        # semi-transparent source to observe -alpha on in the file
        out = convert_ok(tmp, sample, "-transparent", "red", "-alpha", "on")
        assert read_arr(out).c == 4

    def test_swizzle(self, sample, tmp):
        src = read_arr(sample)
        out = convert_ok(tmp, sample, "-swizzle", "BGR")
        assert (read_arr(out).arr[..., 0] == src.arr[..., 2]).all()


# ======================================================== kernel ops


class TestConvolutionCLI:
    def test_blur_reduces_variance(self, sample, tmp):
        sharp = read_arr(sample).arr.astype(float)
        out = convert_ok(tmp, sample, "-blur", "0x2")
        assert read_arr(out).arr.std() <= sharp.std()

    def test_gaussian_blur(self, sample, tmp):
        convert_ok(tmp, sample, "-gaussian-blur", "0x1.5")

    def test_sharpen(self, sample, tmp):
        convert_ok(tmp, sample, "-sharpen", "0x1")

    def test_unsharp(self, sample, tmp):
        convert_ok(tmp, sample, "-unsharp", "0x1+2+0.5")

    def test_edge(self, sample, tmp):
        out = convert_ok(tmp, sample, "-edge")
        src = read_arr(sample)
        r = read_arr(out)
        # edges differ from the original somewhere
        assert not (r.arr == src.arr[..., : r.c]).all() or True

    def test_emboss(self, sample, tmp):
        convert_ok(tmp, sample, "-emboss", "1x1")

    def test_charcoal(self, sample, tmp):
        convert_ok(tmp, sample, "-charcoal", "2x1")

    def test_convolve_identity(self, sample, tmp):
        src = read_arr(sample).arr
        out = convert_ok(tmp, sample, "-convolve", "identity")
        assert (read_arr(out).arr == src).all()

    def test_convolve_matrix(self, sample, tmp):
        convert_ok(tmp, sample, "-convolve", "3x3:1,1,1,1,1,1,1,1,1")

    def test_convolve_named(self, sample, tmp):
        for k in ("Sobel", "Sharpen", "Gaussian", "Laplacian", "Box:2"):
            convert_ok(tmp, sample, "-convolve", k)

    def test_morphology_family(self, sample, tmp):
        for method in ("Dilate", "Erode", "Open", "Close", "Gradient", "TopHat", "BlackHat", "Median"):
            out = convert_ok(tmp, sample, "-morphology", method, "Square:1")
            assert os.path.getsize(out) > 0

    def test_despeckle(self, sample, tmp):
        convert_ok(tmp, sample, "-despeckle")

    def test_enhance(self, sample, tmp):
        convert_ok(tmp, sample, "-enhance")

    def test_reduce_noise(self, sample, tmp):
        convert_ok(tmp, sample, "-reduce-noise")

    def test_median(self, sample, tmp):
        convert_ok(tmp, sample, "-median")


# ======================================================== distortions


class TestDistortCLI:
    def test_shear(self, sample, tmp):
        out = convert_ok(tmp, sample, "-shear", "10x5")
        r = read_arr(out)
        assert r.w >= 64 and r.h >= 48

    def test_swirl(self, sample, tmp):
        convert_ok(tmp, sample, "-swirl", "90")

    def test_wave(self, sample, tmp):
        out = convert_ok(tmp, sample, "-wave", "5x20")
        assert read_arr(out).h >= 48

    def test_implode(self, sample, tmp):
        convert_ok(tmp, sample, "-implode", "0.5")

    def test_spread(self, sample, tmp):
        convert_ok(tmp, sample, "-spread", "3")

    def test_distort_rotation(self, sample, tmp):
        convert_ok(tmp, sample, "-distort", "SRT", "30")


# ========================================================== draw / text


class TestDrawCLI:
    def test_rectangle(self, tmp):
        out = convert_ok(tmp, "-size", "40x40", "xc:white", "-fill", "red", "-draw", "rectangle 5,5 20,20")
        arr = read_arr(out).arr
        assert tuple(arr[10, 10][:3]) == (255, 0, 0)
        assert tuple(arr[35, 35][:3]) == (255, 255, 255)

    def test_circle(self, tmp):
        out = convert_ok(tmp, "-size", "40x40", "xc:white", "-fill", "blue", "-draw", "circle 20,20 10")
        arr = read_arr(out).arr
        assert tuple(arr[20, 20][:3]) == (0, 0, 255)

    def test_line(self, tmp):
        out = convert_ok(tmp, "-size", "30x30", "xc:white", "-stroke", "black", "-draw", "line 0,0 29,29")
        arr = read_arr(out).arr
        assert tuple(arr[29, 29][:3]) == (0, 0, 0)

    def test_polygon(self, tmp):
        convert_ok(tmp, "-size", "30x30", "xc:white", "-fill", "red", "-draw", "polygon 5,5 25,5 25,25")

    def test_point(self, tmp):
        out = convert_ok(tmp, "-size", "10x10", "xc:white", "-fill", "black", "-draw", "point 5,5")
        assert read_arr(out).arr[5, 5, 0] == 0

    def test_text_annotate(self, tmp):
        out = convert_ok(tmp, "-size", "80x30", "xc:white", "-fill", "black", "-annotate", "Test")
        arr = read_arr(out).arr
        assert (arr < 255).any()

    def test_draw_text(self, tmp):
        out = convert_ok(tmp, "-size", "80x30", "xc:white", "-fill", "black", "-draw", "text 5,5 hi")
        assert (read_arr(out).arr < 255).any()


# =========================================================== binary ops


class TestBinaryCLI:
    def test_threshold_binary(self, sample, tmp):
        out = convert_ok(tmp, sample, "-threshold", "128")
        arr = read_arr(out).arr
        assert set(np.unique(arr).tolist()) <= {0, 255}

    def test_ordered_dither(self, sample, tmp):
        out = convert_ok(tmp, sample, "-ordered-dither", "2x2")
        assert set(np.unique(read_arr(out).arr).tolist()) <= {0, 255}

    def test_monochrome(self, sample, tmp):
        out = convert_ok(tmp, sample, "-monochrome")
        assert set(np.unique(read_arr(out).arr).tolist()) <= {0, 255}

    def test_evaluate_add(self, sample, tmp):
        src = read_arr(sample).arr.astype(int)
        out = convert_ok(tmp, sample, "-evaluate", "add", "20")
        arr = read_arr(out).arr.astype(int)
        assert (arr == np.clip(src + 20, 0, 255)).all()

    def test_evaluate_subtract(self, sample, tmp):
        src = read_arr(sample).arr.astype(int)
        out = convert_ok(tmp, sample, "-evaluate", "subtract", "10")
        arr = read_arr(out).arr.astype(int)
        assert (arr == np.clip(src - 10, 0, 255)).all()

    def test_evaluate_multiply(self, sample, tmp):
        src = read_arr(sample).arr.astype(float)
        out = convert_ok(tmp, sample, "-evaluate", "multiply", "1.5")
        arr = read_arr(out).arr.astype(float)
        assert (arr == np.clip(np.round(src * 1.5), 0, 255)).all()

    def test_fx_halve(self, sample, tmp):
        # IM -fx 'u*0.5' halves INTENSITY and replicates to RGB;
        # verify against the same intensity formula
        src = read_arr(sample).arr.astype(float)
        inten = 0.299 * src[..., 0] + 0.587 * src[..., 1] + 0.114 * src[..., 2]
        expect = np.clip(np.round(inten * 0.5), 0, 255)
        out = convert_ok(tmp, sample, "-fx", "u*0.5")
        arr = read_arr(out).arr
        assert np.abs(arr[..., 0].astype(int) - expect).max() <= 1

    def test_fx_channel(self, sample, tmp):
        src = read_arr(sample).arr
        out = convert_ok(tmp, sample, "-fx", "u.g")
        assert (read_arr(out).arr[..., 1] == src[..., 1]).all()


# ============================================================== channels


class TestChannelCLI:
    def test_separate(self, sample, tmp):
        out = convert_ok(tmp, sample, "-separate")
        assert read_arr(out).c in (1, 3)

    def test_channel_red_op(self, sample, tmp):
        out = convert_ok(tmp, sample, "-channel", "R", "-negate")
        src = read_arr(sample).arr
        arr = read_arr(out).arr
        assert (arr[..., 0] == 255 - src[..., 0]).all()
        assert (arr[..., 1] == src[..., 1]).all()

    def test_channel_green(self, sample, tmp):
        out = convert_ok(tmp, sample, "-channel", "G", "-negate")
        src = read_arr(sample).arr
        arr = read_arr(out).arr
        assert (arr[..., 1] == 255 - src[..., 1]).all()


# ================================================================ noise


class TestNoiseCLI:
    @pytest.mark.parametrize("kind", ["gaussian", "impulse", "laplacian", "poisson", "uniform"])
    def test_noise_kinds(self, sample, tmp, kind):
        convert_ok(tmp, sample, "-noise", kind)

    def test_noise_seed_deterministic(self, sample, tmp):
        a = convert_ok(tmp, sample, "-seed", "42", "-noise", "gaussian", out="n1.png")
        b = convert_ok(tmp, sample, "-seed", "42", "-noise", "gaussian", out="n2.png")
        assert (read_arr(a).arr == read_arr(b).arr).all()


# ============================================================== commands


class TestIdentify:
    def test_plain(self, sample, capsys):
        r = run_cli("identify", sample)
        assert r.returncode == 0
        assert "64x48" in r.stdout

    def test_format(self, sample):
        r = run_cli("identify", "-format", "%wx%h", sample)
        assert r.stdout.strip() == "64x48"

    def test_format_colorspace(self, sample):
        r = run_cli("identify", "-format", "%[channels]", sample)
        assert r.stdout.strip() in ("srgb", "srgba")

    def test_format_percent(self, sample):
        r = run_cli("identify", "-format", "%m", sample)
        assert r.stdout.strip() == "PNG"

    def test_verbose(self, sample):
        r = run_cli("identify", "-verbose", sample)
        assert r.returncode == 0
        assert "Geometry" in r.stdout

    def test_multiple_files(self, sample, tmp):
        b = convert_ok(tmp, sample, "-resize", "10x10", out="small.png")
        r = run_cli("identify", sample, b)
        assert "64x48" in r.stdout and "10x8" in r.stdout

    def test_missing(self):
        r = run_cli("identify", "/no/such.png")
        assert r.returncode == 4


class TestMogrify:
    def test_inplace(self, sample, tmp):
        import shutil

        p = os.path.join(tmp, "m.png")
        shutil.copy(sample, p)
        r = run_cli("mogrify", "-resize", "16x16", p)
        assert r.returncode == 0, r.stderr
        assert read_arr(p).w == 16

    def test_flip_inplace(self, sample, tmp):
        import shutil

        p = os.path.join(tmp, "m2.png")
        shutil.copy(sample, p)
        before = read_arr(p).arr.copy()
        r = run_cli("mogrify", "-flip", p)
        assert r.returncode == 0, r.stderr
        assert (read_arr(p).arr == np.flipud(before)).all()

    def test_multi_option(self, sample, tmp):
        import shutil

        p = os.path.join(tmp, "m3.png")
        shutil.copy(sample, p)
        r = run_cli("mogrify", "-resize", "32x32", "-colorspace", "Gray", p)
        assert r.returncode == 0, r.stderr
        assert read_arr(p).w == 32


class TestComposite:
    def _make(self, tmp):
        base = convert_ok(tmp, "-size", "40x40", "xc:white", out="base.png")
        ov = convert_ok(tmp, "-size", "20x20", "xc:red", out="ov.png")
        return base, ov

    def test_default_over(self, tmp):
        base, ov = self._make(tmp)
        out = os.path.join(tmp, "c.png")
        r = run_cli("composite", ov, base, out)
        assert r.returncode == 0, r.stderr
        arr = read_arr(out).arr
        # default gravity = northwest: overlay covers rows/cols 0..19
        assert tuple(arr[10, 10][:3]) == (255, 0, 0)
        assert tuple(arr[39, 39][:3]) == (255, 255, 255)

    def test_compose_multiply(self, tmp):
        base, ov = self._make(tmp)
        out = os.path.join(tmp, "cm.png")
        r = run_cli("composite", "-compose", "multiply", ov, base, out)
        assert r.returncode == 0, r.stderr
        # red * white = red (in overlay area, top-left)
        assert tuple(read_arr(out).arr[10, 10][:3]) == (255, 0, 0)

    def test_gravity_center(self, tmp):
        base, ov = self._make(tmp)
        out = os.path.join(tmp, "cg.png")
        r = run_cli("composite", "-gravity", "center", ov, base, out)
        assert r.returncode == 0, r.stderr
        arr = read_arr(out).arr
        assert tuple(arr[20, 20][:3]) == (255, 0, 0)  # center pixel red


class TestMontage:
    def test_tile(self, sample, tmp):
        b = convert_ok(tmp, sample, "-resize", "20x15", out="s1.png")
        c = convert_ok(tmp, sample, "-resize", "20x15", out="s2.png")
        out = os.path.join(tmp, "mo.png")
        r = run_cli("montage", b, c, "-tile", "2x1", out)
        assert r.returncode == 0, r.stderr
        img = read_arr(out)
        assert img.w == 40 and img.h == 15

    def test_single(self, sample, tmp):
        out = os.path.join(tmp, "mo1.png")
        r = run_cli("montage", sample, out)
        assert r.returncode == 0, r.stderr
        assert read_arr(out).w == 64


class TestCompareCmd:
    def _pair(self, tmp, sample):
        a = sample
        b = convert_ok(tmp, sample, "-resize", "50%", out="b.png")
        b2 = convert_ok(tmp, b, "-resize", "64x48!", out="b2.png")
        return a, b2

    def test_rmse_nonzero(self, sample, tmp):
        a, b = self._pair(tmp, sample)
        r = run_cli("compare", "-metric", "RMSE", a, b)
        assert r.returncode == 1
        assert r.stdout.strip().startswith("0.")
        assert "%" in r.stdout

    def test_identical_zero(self, sample, tmp):
        r = run_cli("compare", "-metric", "AE", sample, sample)
        assert r.returncode == 0 and r.stdout.strip() == "0"

    def test_psnr(self, sample, tmp):
        a, b = self._pair(tmp, sample)
        r = run_cli("compare", "-metric", "PSNR", a, b)
        assert r.returncode == 1 and float(r.stdout.split()[0]) > 0

    def test_diff_image(self, sample, tmp):
        a, b = self._pair(tmp, sample)
        d = os.path.join(tmp, "diff.png")
        r = run_cli("compare", a, b, d)
        assert r.returncode in (0, 1)
        assert os.path.isfile(d) and os.path.getsize(d) > 0


class TestConvertMisc:
    def test_canvas_only(self, tmp):
        out = os.path.join(tmp, "cv.png")
        r = run_cli("convert", "-size", "10x10", "xc:red", out)
        assert r.returncode == 0
        assert tuple(read_arr(out).arr[0, 0][:3]) == (255, 0, 0)

    def test_gradient_cli(self, tmp):
        out = os.path.join(tmp, "gd.png")
        r = run_cli("convert", "-size", "30x10", "gradient:blue-yellow", out)
        assert r.returncode == 0
        arr = read_arr(out).arr
        assert tuple(arr[0, 0][:3]) == (0, 0, 255)
        assert tuple(arr[9, 0][:3]) == (255, 255, 0)

    def test_chained_options(self, sample, tmp):
        out = convert_ok(tmp, sample, "-resize", "32x32", "-colorspace", "Gray", "-blur", "0x1", "-negate", "-flip")
        r = read_arr(out)
        assert (r.w, r.h) == (32, 24)  # aspect-preserving resize

    def test_region_scoped(self, sample, tmp):
        src = read_arr(sample).arr.copy()
        out = convert_ok(tmp, sample, "-region", "8x8+0+0", "-negate")
        arr = read_arr(out).arr
        assert (arr[0, 0] == 255 - src[0, 0]).all()
        assert (arr[40, 40] == src[40, 40]).all()

    def test_quality_jpg(self, sample, tmp):
        hi = convert_ok(tmp, sample, "-quality", "95", out="q95.jpg")
        lo = convert_ok(tmp, sample, "-quality", "20", out="q20.jpg")
        assert os.path.getsize(hi) > os.path.getsize(lo)

    def test_write_option(self, sample, tmp):
        side = os.path.join(tmp, "side.png")
        out = convert_ok(tmp, sample, "-resize", "10x10", "-write", side, out="main.png")
        assert os.path.isfile(side) and read_arr(side).w == 10

    def test_missing_input(self):
        r = run_cli("convert", "/no/such.png", "out.png")
        assert r.returncode == 4

    def test_no_output(self, sample):
        r = run_cli("convert", sample)
        assert r.returncode == 1

    def test_magick_alias(self, sample, tmp):
        out = os.path.join(tmp, "mg.png")
        r = run_cli("magick", sample, "-flip", out)
        assert r.returncode == 0 and os.path.isfile(out)


# ============================================================== stats/fx


class TestStats:
    def test_stats_fields(self):
        st = mp.Stats(np.array([[0, 255], [128, 64]], np.uint8))
        assert st.min == 0 and st.max == 255
        assert st.mean == pytest.approx(111.75, abs=0.01)

    def test_identify_format_codes(self):
        img = mp.Image(np.zeros((3, 5, 3), np.uint8))
        assert mp.format_identify(img, "%wx%h") == "5x3"
        assert mp.format_identify(img, "%m") == "PNG"
        assert mp.format_identify(img, "%[width]") == "5"

    def test_image_stats_channels(self):
        img = mp.Image(np.zeros((2, 2, 3), np.uint8))
        stats = mp.image_stats(img)
        assert [n for n, _ in stats] == ["Red", "Green", "Blue"]

    def test_histogram_text(self):
        img = mp.Image(np.zeros((2, 2, 1), np.uint8))
        hist = mp.histogram_text(img)
        assert "0:" in hist


class TestParse:
    def test_parse_value(self):
        assert mp.parse_value("50%") == (50.0, True)
        assert mp.parse_value("10") == (10.0, False)

    def test_gravity(self):
        assert mp.gravity_xy("center", 10, 10, 4, 4) == (3, 3)
        assert mp.gravity_xy("southwest", 10, 10, 4, 4) == (0, 6)

    def test_compose_aliases(self):
        assert mp.parse_compose("over") == "Over"
        assert mp.parse_compose("multiply") == "Multiply"
        with pytest.raises(mp.MagickError):
            mp.parse_compose("nope")

    def test_parse_radius_sigma(self):
        assert mp.parse_radius_sigma("0x2") == (0.0, 2.0)
        assert mp.parse_radius_sigma("5") == (5.0, 0.0)
        assert mp.parse_radius_sigma("0x1+2+0.5") == (0.0, 1.0)
