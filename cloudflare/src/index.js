export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (url.pathname === "/download" || url.pathname === "/download/usapi-extension.zip") {
      const upstream = await fetch(env.GITHUB_ZIP_URL, {
        cf: { cacheTtl: 300, cacheEverything: true },
      });
      if (!upstream.ok) {
        return new Response("Extension package not found on upstream.", { status: 502 });
      }
      return new Response(upstream.body, {
        status: 200,
        headers: {
          "Content-Type": "application/zip",
          "Content-Disposition": 'attachment; filename="usapi-extension.zip"',
          "Cache-Control": "public, max-age=300",
        },
      });
    }

    const html = `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>USAPI Chrome Extension Download</title>
  <style>
    body { margin:0; background:#0b1120; color:#e2e8f0; font-family:system-ui,sans-serif; display:flex; min-height:100vh; align-items:center; justify-content:center; padding:24px; }
    .card { max-width:520px; background:#111827; border:1px solid #1f2937; border-radius:14px; padding:28px; }
    h1 { margin:0 0 8px 0; color:#38bdf8; font-size:24px; }
    p { color:#94a3b8; line-height:1.5; }
    .btn { display:inline-block; margin:16px 0; background:#0284c7; color:#fff; text-decoration:none; padding:12px 20px; border-radius:8px; font-weight:700; }
    ol { padding-left:20px; color:#cbd5e1; line-height:1.7; }
    code { background:#0f172a; padding:2px 6px; border-radius:4px; color:#38bdf8; }
  </style>
</head>
<body>
  <div class="card">
    <h1>USAPI Chrome Extension</h1>
    <p>1-Click Session, API Auto-Recorder, and Semantic DOM Map for AI Agents.</p>
    <a class="btn" href="/download/usapi-extension.zip">Download Extension (.zip)</a>
    <ol>
      <li>Unzip <code>usapi-extension.zip</code></li>
      <li>Open <code>chrome://extensions</code> and enable <strong>Developer mode</strong></li>
      <li>Click <strong>Load unpacked</strong> and select the unzipped folder</li>
    </ol>
  </div>
</body>
</html>`;

    return new Response(html, {
      headers: { "Content-Type": "text/html; charset=utf-8" },
    });
  },
};
