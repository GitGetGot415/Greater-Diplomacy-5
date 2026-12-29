#!/usr/bin/env bash
# Build the small FFmpeg programs that export timelapse videos on desktop.
#
#     bash scripts/dependencies/build_video_encoder.sh WORK_DIR [windows linux macos]
#
# A normal FFmpeg is larger than 80 MB because it holds hundreds of formats.
# These builds hold only the parts that data/io/video_export.py uses: raw
# pictures in, H.264 in an MP4 file out.
#
# Run this on Linux or in WSL. One run builds every platform, because Zig is a C
# compiler for all of them. These programs must be on PATH:
#     zig make nasm pkg-config curl git tar xz llvm-lipo
# conda-forge has all of them, in the packages
#     zig make nasm pkg-config curl git tar xz llvm-tools
#
# WORK_DIR holds the downloads and object files. Use a folder outside the
# repository. The finished programs go into the repository root, beside the audio
# libraries. data/io/game_files.py names them.
#
# FFmpeg with x264 uses the GNU General Public License. The versions below are
# the source code of the programs in the repository.
set -euo pipefail

FFMPEG_VERSION=8.1.4
FFMPEG_URL="https://ffmpeg.org/releases/ffmpeg-$FFMPEG_VERSION.tar.xz"
X264_URL="https://code.videolan.org/videolan/x264.git"
X264_COMMIT=b35605ace3ddf7c1a5d67a2eb553f034aef41d55

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mkdir -p "${1:?Give a work folder outside the repository.}" && cd "$1" && pwd)"
shift
PLATFORMS=("$@")
[ $# -gt 0 ] || PLATFORMS=(windows linux macos)
JOBS="$(nproc)"

cd "$WORK"
if [ ! -d "ffmpeg-$FFMPEG_VERSION" ]; then
    curl -fsSL -o ffmpeg.tar.xz "$FFMPEG_URL"
    tar -xf ffmpeg.tar.xz
    # Zig does not accept these macOS linker flags, which repeat its defaults.
    sed -i 's/ -Wl,-dynamic,-search_paths_first//' "ffmpeg-$FFMPEG_VERSION/configure"
fi
if [ ! -d x264 ]; then
    git init -q x264
    git -C x264 fetch -q --depth 1 "$X264_URL" "$X264_COMMIT"
    git -C x264 checkout -q FETCH_HEAD
fi

# build NAME ZIG_TARGET X264_HOST FFMPEG_OS FFMPEG_ARCH PROGRAM
build() {
    local name=$1 target=$2 host=$3 system=$4 arch=$5 program=$6
    local cc="zig cc -target $target" prefix="$WORK/$name/install"
    rm -rf "${WORK:?}/$name"
    mkdir -p "$WORK/$name/x264" "$WORK/$name/ffmpeg"

    # x264 uses NASM for x86 processors and the C compiler for ARM assembly.
    local assembler=nasm
    [ "$arch" = x86_64 ] || assembler="$cc"
    cp -r x264/. "$WORK/$name/x264"
    (cd "$WORK/$name/x264"
     CC="$cc" AR="zig ar" RANLIB="zig ranlib" STRIP=true AS="$assembler" ./configure \
        --host="$host" --prefix="$prefix" --enable-static --enable-pic --disable-cli \
        --disable-opencl --disable-interlaced --bit-depth=8 --chroma-format=420
     make -j"$JOBS" install-lib-static)

    # With debug information off, configure adds flags for GNU ld that Zig does not accept.
    # The -s linker flag below removes the debug information.
    local debug=--disable-debug
    [ "$system" != mingw32 ] || debug=--enable-debug

    (cd "$WORK/$name/ffmpeg"
     PKG_CONFIG_PATH="$prefix/lib/pkgconfig" "$WORK/ffmpeg-$FFMPEG_VERSION/configure" \
        --cc="$cc" --cxx="zig c++ -target $target" --host-cc="zig cc" --ar="zig ar" --ranlib="zig ranlib" --nm="llvm-nm" \
        --enable-cross-compile --target-os="$system" --arch="$arch" --pkg-config=pkg-config \
        --pkg-config-flags=--static --disable-stripping --extra-ldflags=-s \
        --disable-everything --disable-autodetect --disable-network --disable-doc "$debug" \
        --disable-avdevice --disable-ffplay --disable-ffprobe --enable-small \
        --enable-gpl --enable-libx264 --enable-encoder=libx264 \
        --enable-demuxer=rawvideo --enable-decoder=rawvideo --enable-muxer=mp4 \
        --enable-protocol=pipe,file --enable-filter=scale
     make -j"$JOBS" "$program")
}

for platform in "${PLATFORMS[@]}"; do
    case $platform in
        windows)
            build windows x86_64-windows-gnu x86_64-w64-mingw32 mingw32 x86_64 ffmpeg.exe
            cp windows/ffmpeg/ffmpeg.exe "$ROOT/win64-ffmpeg.exe" ;;
        linux)
            # musl puts the C library inside the program, so any distribution can run it.
            build linux x86_64-linux-musl x86_64-linux-gnu linux x86_64 ffmpeg
            cp linux/ffmpeg/ffmpeg "$ROOT/lin64-ffmpeg" ;;
        macos)
            build macos-arm64 aarch64-macos.11.0-none aarch64-apple-darwin darwin aarch64 ffmpeg
            build macos-x86_64 x86_64-macos.11.0-none x86_64-apple-darwin darwin x86_64 ffmpeg
            llvm-lipo -create macos-arm64/ffmpeg/ffmpeg macos-x86_64/ffmpeg/ffmpeg -output "$ROOT/mac64-ffmpeg" ;;
        *)
            echo "Unknown platform: $platform" >&2
            exit 1 ;;
    esac
done
ls -l "$ROOT"/*-ffmpeg*
