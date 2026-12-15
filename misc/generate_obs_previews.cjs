/*
 * Rebuild the OBS catalog images after changing a template.
 * Requires Playwright and Chromium; see template/thumbnails/README.md.
 */
const fs = require("node:fs/promises");
const path = require("node:path");
const { chromium } = require("playwright");

const root = path.resolve(__dirname, "..");
const output = path.join(root, "template", "thumbnails");
const size = {
    history_cursong: [2176, 1424], rival: [2480, 560], today_result: [1200, 720],
    nowplaying_v2: [1200, 500], nowplaying_v1: [780, 950], sdvx_stats: [1920, 1080],
    total_vf_v2: [1200, 1000], left_extra: [1200, 500],
    whole_layout_1: [1920, 1080], whole_layout_2: [1920, 1080],
};

const titles = ["Neon Circuit", "Starlight Drive", "Pulse Reactor", "Glass Horizon",
    "Crystal Echo", "Night Signal", "Photon Drift", "Cascade", "Sonic Bloom", "Binary Skies"];
const palettes = [["#08a0d8", "#161943"], ["#a3369a", "#221943"], ["#41ba9c", "#182b47"]];
function jacket(i) {
    const [bright, dark] = palettes[i % palettes.length];
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 180">
    <defs><linearGradient id="g" x2="1" y2="1"><stop stop-color="${bright}"/><stop offset="1" stop-color="${dark}"/></linearGradient></defs>
    <rect width="180" height="180" fill="url(#g)"/>
    <g transform="translate(90 90) rotate(${i * 17})" fill="none" stroke="#ebfaff">
        <rect x="-45" y="-45" width="90" height="90" rx="12" stroke-opacity=".5" stroke-width="2"/>
        <path d="M-66 0 0-66 66 0 0 66z M-32 0 0-32 32 0 0 32z" stroke-width="2"/>
        <circle r="12" fill="#ebfaff"/>
    </g></svg>`;
    return "data:image/svg+xml;base64," + Buffer.from(svg).toString("base64");
}

const rows = Array.from({ length: 51 }, (_, i) => ({
    title: titles[i % titles.length], lv: 20 - (i % 5), difficulty: ["EXH", "MXM", "VVD"][i % 3],
    grade: ["S", "AAA+", "AAA"][i % 3], score: 9973842 - i * 6327,
    exscore: 6113 - i * 18, max_exscore: 6150, lamp: (i % 4) + 2,
    pre_score: 9895701 - i * 6213, pre_lamp: 2, is_score_updated: i % 3 === 0,
    jacket_img: jacket(i), date: `12/${15 - (i % 11)}`, rank: i + 1, vf: 412 - i,
}));
const cursong = {
    title: titles[0], lv: 19, difficulty: "MXM", best_score: rows[0].score,
    best_lamp: 5, vf: 406, gradeS_tier: "A", PUC_tier: "B",
    items: rows.slice(0, 5),
    rival_items: ["LUMEN", "SAMPLE", "ORBIT", "SPARK"].map((player, i) => ({
        rank: i + 1, player, lamp: 5 - i, score: rows[i].score, diff: (1 - i) * 6327,
        exscore: rows[i].exscore, is_me: i === 1,
    })),
};
const lvs = Object.fromEntries(Array.from({ length: 7 }, (_, i) => [14 + i, {
    puc: 42 - i * 5, uc: 60 - i * 6, maxxive: 42 - i * 3, exc: 37, clear: 23 + i * 4,
    failed: 5 + i, noplay: 12 + i * 6, s: 109 - i * 10, aaa_plus: 39, aaa: 27,
    average: 9951253 - 34257 * i,
}]));
const messages = {
    cursong, today_results: { items: rows.slice(0, 10) },
    nowplaying: { title: titles[0], artist: "SAMPLE ARTIST", level: 19, difficulty: "MXM",
        images: { jacket: jacket(0) } },
    stats: { player_name: "SAMPLE", date: "2026-12-15", total_vf: "20.142", total_vf_diff: 0.018, lvs },
    session_stats: { plays: 24, uptime_seconds: 6944, playtime_seconds: 3108, vf: 20142, vf_delta: 18 },
    vf: { items: rows.map((row, i) => ({ ...row, lamp: ["uc", "maxxive", "exc"][i % 3] })) },
};

async function main() {
    await fs.mkdir(output, { recursive: true });
    const browser = await chromium.launch({
        executablePath: process.env.CHROMIUM_EXECUTABLE || undefined,
        args: ["--no-sandbox"],
    });
    try {
        const page = await browser.newPage();
        const types = { ".html": "text/html; charset=utf-8", ".css": "text/css",
            ".js": "text/javascript", ".png": "image/png", ".woff2": "font/woff2" };
        const errors = [];
        page.on("pageerror", error => errors.push(String(error)));
        // Use a synthetic origin and never connect to OBS or a live SDVX server.
        await page.route("**/*", async route => {
            const url = new URL(route.request().url());
            if (url.origin !== "http://obs-preview.local") return route.abort();
            const filename = path.join(root, url.pathname.slice(1));
            try {
                if (url.pathname === "/template/sdvx_ws_client.js") {
                    const body = `const samples = ${JSON.stringify(messages)};
                        globalThis.SDVXWebSocketClient = { connect(options) {
                            options.onState?.("connected");
                            options.onData?.(samples[options.target]);
                        }};`;
                    return route.fulfill({ contentType: types[".js"], body });
                }
                if (url.pathname === "/template/player_icon.png") {
                    return route.fulfill({ contentType: "image/svg+xml", body: Buffer.from(jacket(2).split(",")[1], "base64") });
                }
                return route.fulfill({ contentType: types[path.extname(filename)], body: await fs.readFile(filename) });
            } catch (error) {
                if (error.code !== "ENOENT") throw error;
                return route.fulfill({ status: 404, body: "" });
            }
        });
        await page.addInitScript(() => {
            document.addEventListener("DOMContentLoaded", () => {
                document.documentElement.style.background = "#141923";
                const stage = document.querySelector(".stage");
                if (stage) {
                    // Label the intentionally empty game region in both composite samples.
                    const game = stage.querySelector(".game-frame");
                    if (game) {
                        const label = document.createElement("div");
                        label.textContent = "GAME CAPTURE";
                        label.style.cssText = "position:absolute;inset:0;display:grid;place-items:center;color:#70809b;font:22px sans-serif;letter-spacing:.22em;pointer-events:none";
                        game.append(label);
                    }
                }
            });
        });
        for (const [name, [width, height]] of Object.entries(size)) {
            await page.setViewportSize({ width, height });
            await page.goto(`http://obs-preview.local/template/${name}.html`, { waitUntil: "networkidle" });
            for (const frame of page.frames()) {
                await frame.evaluate(async () => {
                    await document.fonts.ready;
                    await Promise.allSettled([...document.images].map(image => image.decode()));
                });
            }
            // Use the actual browser-source viewport and downsample to catalog resolution.
            const screenshot = await page.screenshot();
            const preview = await browser.newPage({ viewport: { width: 1, height: 1 } });
            try {
                const png = await preview.evaluate(async ({ data, width, height }) => {
                    const image = new Image();
                    image.src = "data:image/png;base64," + data;
                    await image.decode();
                    const scale = Math.min(800 / width, 600 / height, 1);
                    const canvas = document.createElement("canvas");
                    canvas.width = Math.round(width * scale);
                    canvas.height = Math.round(height * scale);
                    const ctx = canvas.getContext("2d");
                    ctx.imageSmoothingQuality = "high";
                    ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
                    return canvas.toDataURL("image/png").split(",")[1];
                }, { data: screenshot.toString("base64"), width, height });
                await fs.writeFile(path.join(output, name + ".png"), Buffer.from(png, "base64"));
            } finally {
                await preview.close();
            }
            if (errors.length) throw new Error(`${name}: ${errors.join("; ")}`);
        }
    } finally {
        await browser.close();
    }
}

main().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
