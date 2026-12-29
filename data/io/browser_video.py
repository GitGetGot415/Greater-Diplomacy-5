"""Encode video with the browser's WebCodecs, for the web and Android versions."""

import json
import os

import pygame

from data.io import mp4_file

#: Pictures that may wait in the browser's encoder. Each one holds several megabytes.
MAX_WAITING_PICTURES = 2
PICTURE_FILE = "timelapse_picture.raw"
DATA_FILE = "timelapse_video.h264"

# One export runs at a time, so one encoder state is enough. Python reads
# window.__gd5_video.report() once per frame, because it cannot wait for a promise.
_BRIDGE = """
window.__gd5_video = (function() {
    // High, Main, and Baseline H.264 at level 4. Phones can lack the first two.
    const CODECS = ['avc1.640028', 'avc1.4d0028', 'avc1.420028'];
    let state = {};

    function settings(codec, width, height, speed) {
        return {codec: codec, width: width, height: height, framerate: speed,
                bitrate: 8000000, latencyMode: 'quality', avc: {format: 'avc'}};
    }

    return {
        check: async function(width, height, speed) {
            const check = state = {supported: null};
            for (const codec of window.VideoEncoder ? CODECS : []) {
                try {
                    if ((await VideoEncoder.isConfigSupported(settings(codec, width, height, speed))).supported) {
                        check.codec = codec;
                        check.supported = true;
                        return;
                    }
                } catch (error) {
                    console.log('Video format ' + codec + ': ' + error);
                }
            }
            check.supported = false;
        },
        start: function(codec, width, height, speed) {
            const run = state = {width: width, height: height, speed: speed, samples: [], chunks: [],
                                 config: null, error: null, finished: false};
            const fail = error => { run.error = run.error || String(error); };
            run.encoder = new VideoEncoder({
                output: function(chunk, metadata) {
                    const bytes = new Uint8Array(chunk.byteLength);
                    chunk.copyTo(bytes);
                    run.chunks.push(bytes);
                    run.samples.push({size: bytes.length, key: chunk.type === 'key',
                                      index: Math.round(chunk.timestamp * speed / 1000000)});
                    const config = metadata && metadata.decoderConfig;
                    if (config && config.description && !run.config) {
                        const source = config.description;
                        const view = ArrayBuffer.isView(source)
                            ? new Uint8Array(source.buffer, source.byteOffset, source.byteLength) : new Uint8Array(source);
                        run.config = Array.from(view);
                    }
                },
                error: fail
            });
            try {
                run.encoder.configure(settings(codec, width, height, speed));
            } catch (error) {
                fail(error);
            }
        },
        add: function(path, index) {
            const run = state;
            try {
                const time = 1000000 / run.speed;
                const picture = new VideoFrame(FS.readFile(path), {
                    format: 'RGBA', codedWidth: run.width, codedHeight: run.height,
                    timestamp: Math.round(index * time), duration: Math.round(time)});
                try {
                    // A key picture every ten seconds lets a player jump through the video.
                    run.encoder.encode(picture, {keyFrame: index % (run.speed * 10) === 0});
                } finally {
                    picture.close();
                }
            } catch (error) {
                run.error = run.error || String(error);
            }
        },
        finish: function(path) {
            const run = state;
            run.encoder.flush().then(async function() {
                FS.writeFile(path, new Uint8Array(await new Blob(run.chunks).arrayBuffer()));
                run.chunks = [];
                run.finished = true;
            }).catch(error => { run.error = run.error || String(error); });
        },
        stop: function() {
            if (state.encoder && state.encoder.state !== 'closed') state.encoder.close();
            state = {};
        },
        report: function() {
            return JSON.stringify({supported: state.supported, codec: state.codec, error: state.error,
                                   waiting: state.encoder ? state.encoder.encodeQueueSize : 0,
                                   finished: state.finished,
                                   samples: state.finished ? state.samples : null,
                                   config: state.finished ? state.config : null});
        }
    };
})();
"""
_codec = None


def _browser():
    import platform  # stdlib `platform`, patched by pygbag with `.window` on web
    return platform.window


def _report():
    report = json.loads(_browser().eval("window.__gd5_video.report()"))
    if report.get("error"):
        raise RuntimeError(f"The browser could not encode the video. {report['error']}")
    return report


def supported_steps(size, speed):
    """Ask the browser for an H.264 encoder. Yield None while it answers, then return a bool."""
    global _codec
    if _codec is None:
        _browser().eval(_BRIDGE)
        _browser().eval(f"void window.__gd5_video.check({size[0]}, {size[1]}, {speed})")
        while (report := _report())["supported"] is None:
            yield None
        _codec = report.get("codec") or ""
    return bool(_codec)


def encode_steps(path, count, size, speed, draw, status):
    """Yield status once for each picture and once to finish. Yield None while the browser works."""
    browser = _browser()
    browser.eval(f"window.__gd5_video.start({json.dumps(_codec)}, {size[0]}, {size[1]}, {speed})")
    try:
        for index in range(count):
            yield status
            while _report()["waiting"] >= MAX_WAITING_PICTURES:
                yield None
            with open(PICTURE_FILE, "wb") as file:
                file.write(pygame.image.tobytes(draw(index), "RGBA"))
            browser.eval(f"window.__gd5_video.add({json.dumps(os.path.abspath(PICTURE_FILE))}, {index})")
        yield status
        browser.eval(f"window.__gd5_video.finish({json.dumps(os.path.abspath(DATA_FILE))})")
        while not (report := _report())["finished"]:
            yield None
        if not report["config"]:
            raise RuntimeError("The browser did not describe the video.")
        with open(DATA_FILE, "rb") as file:
            mp4_file.write_mp4(path, size, speed, report["samples"], bytes(report["config"]), file.read())
    finally:
        browser.eval("window.__gd5_video.stop()")
        for name in (PICTURE_FILE, DATA_FILE):
            if os.path.exists(name):
                os.remove(name)
