"""WSL Chrome에서 Next.js 프로덕션 청크와 Chrome 지도를 실제로 시험한다."""

import argparse
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).parent


def available_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(url, process, log):
    for _ in range(150):
        if process.poll() is not None:
            break
        try:
            with urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except (TimeoutError, URLError):
            time.sleep(0.2)
    raise RuntimeError(f"{url}\n{log.read_text(errors='replace')[-4000:]}")


def chrome_debug_url(profile, process, log):
    port_file = profile / "DevToolsActivePort"
    for _ in range(150):
        if process.poll() is not None:
            break
        if port_file.is_file():
            port = port_file.read_text().partition("\n")[0]
            if port.isdecimal():
                return f"http://127.0.0.1:{port}"
        time.sleep(0.2)
    raise RuntimeError(log.read_text(errors="replace")[-4000:])


def build_fixture(folder, next_deps):
    modules = next_deps.resolve() / "node_modules"
    (folder / "node_modules").symlink_to(modules, target_is_directory=True)
    (folder / "package.json").write_text('{"name":"webmap-chrome-test","private":true}')
    (folder / "next.config.mjs").write_text("export default { experimental: { cpus: 2 } };")
    app = folder / "app"
    app.mkdir()
    (app / "layout.js").write_text("export default function Root({children}) {return <html><body>{children}</body></html>}")
    (app / "page.js").write_text("""'use client';
export default function Shop() {
  return <main>
    <h1>상품 탐색 시험</h1>
    <button id="detail" onClick={() => import('./detail').then(mod => mod.openDetail(42))}>상세 보기</button>
    <button id="save" onClick={() => fetch('/api/items/42/detail', {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({label:'LOCAL_FIXTURE_POST 상품'})
    })}>저장</button>
    <button id="preview" onClick={() => fetch('/api/items/preview')}>미실행 미리보기</button>
    <button id="unknown-method" onClick={() => fetch('/api/items/method-unknown', window.requestOptions)}>메서드 분석 시험</button>
    <button id="encoded" onClick={() => fetch('/api/items/상품 목록')}>한글 경로</button>
    <button id="redirect" onClick={() => fetch('/api/redirect')}>리다이렉트</button>
    <button id="after" onClick={() => fetch('/api/items/after-stop')}>종료 후 확인</button>
  </main>;
}
""")
    (app / "detail.js").write_text("""
export function openDetail(id) {
  window.catalogMenu = ['/api/items/export', '/api/items/export'];
  window.catalogReference = '/api/items/42/detail';
  window.catalogConfig = {apiKey:'SYNTHETIC_PRIVATE_314159'};
  return fetch(`/api/items/${id}/detail?view=full`);
}
export function dynamicRequest(url) { return fetch(url); }
""")
    public = folder / "public"
    public.mkdir()
    (public / "callsite-proof.js").write_text("""
function loadProof() { return fetch('/api/items/callsite-proof'); }
function openProof() { return loadProof(); }
window.openProof = openProof;
window.submitFilterProof = () => fetch('/api/items/71/filter-proof', {method:'POST', body:'{}'});
window.savedFilterProof = () => fetch('/api/items/73/filter-proof', {method:'POST', body:'{}'});
""")
    (public / "bundle-caller.js").write_text("""
(globalThis.TURBOPACK || (globalThis.TURBOPACK = [])).push([document.currentScript, 900100, e => {
  const client = e.i(900101), base = "/api/items";
  window.fetchLinkedProof = () => (0, client.request)("GET", base, "/linked-proof");
}]);
""")
    (public / "bundle-wrapper.js").write_text("""
(globalThis.TURBOPACK || (globalThis.TURBOPACK = [])).push([document.currentScript, 900101, e => {
  const request = (method, base, path) => {
    const client = axios.create({baseURL: base});
    return client({method, url: path});
  };
  e.s(["request", 0, request], 900101);
}]);
""")
    value = "Qw7Qz1eT45jX8fM6vK9nB2rU5cP3pJ1L"
    long_url = "https://assets.example.com/" + "x" * 112
    (public / "secret-probe.js").write_text(
        f'window.probe={{title:"한글🧪",apiKey:"{value}",backupToken:"{value}",assetUrl:"{long_url}"}};',
        encoding="utf-8",
    )
    api = app / "api" / "items" / "[...path]"
    api.mkdir(parents=True)
    (api / "route.js").write_text("""
export function GET(request) {
  const syntaxFixtures = {
    'syntax-html': ['text/html', '<section data-fixture="yes"><script>window.syntaxFixtureRan = true</script></section>'],
    'syntax-xml': ['application/xml', '<?xml version="1.0"?><entry id="1">값</entry>'],
    'syntax-css': ['text/css', '.fixture { color: red; }'],
  };
  const fixture = syntaxFixtures[new URL(request.url).pathname.split('/').at(-1)];
  if (fixture) return new Response(fixture[1], {headers:{'Content-Type':fixture[0]}});
  const headers = new Headers({'X-Fixture-Response':'present'});
  headers.append('Set-Cookie','fixture_one=alpha; Path=/; HttpOnly');
  headers.append('Set-Cookie','fixture_two=beta; Path=/');
  return Response.json({result:'LOCAL_FIXTURE_GET'}, {headers});
}
export async function POST(request) {
  const { label } = await request.json();
  if (label === 'ARCHIVED_HTTP_LABEL') {
    const email = 'buyer@example.test';
    return Response.json({echo:label, marker:'🧪', buyer:{email}, seller:{email},
      cardNumber:'4111111111111111', debug:{backendIp:'10.0.0.5'}},
      {headers:{'X-Reply-To':'reply@example.test'}});
  }
  return Response.json({echo:label}, {headers:{'X-Fixture-Response':'present'}});
}
""")
    redirect = app / "api" / "redirect"
    redirect.mkdir(parents=True)
    (redirect / "route.js").write_text("""
export function GET() {
  return new Response(null, {status:302,headers:{Location:'/api/items/redirected','X-Fixture-Stage':'redirect'}});
}
""")
    cache = app / "api" / "cache-proof"
    cache.mkdir(parents=True)
    (cache / "route.js").write_text("""
export function GET() {
  return Response.json({cache:'local'}, {headers:{'Cache-Control':'public, max-age=600'}});
}
""")
    revalidation = app / "api" / "revalidate-proof"
    revalidation.mkdir(parents=True)
    (revalidation / "route.js").write_text("""
export function GET(request) {
  const etag = '"webmap-local-fixture"';
  const headers = {'Cache-Control':'public, max-age=0, must-revalidate', ETag:etag};
  if (request.headers.get('If-None-Match') === etag) {
    return new Response(null, {status:304, headers:{...headers,'X-Fixture-Stage':'revalidated'}});
  }
  return Response.json({cache:'revalidation'}, {headers});
}
""")
    stream = app / "api" / "stream-proof"
    stream.mkdir(parents=True)
    (stream / "route.js").write_text("""
export function GET() {
  let timer;
  const stream = new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode('data: local fixture\\n\\n'));
      timer = setTimeout(() => controller.close(), 12000);
      timer.unref();
    },
    cancel() { clearTimeout(timer); },
  });
  return new Response(stream, {headers:{'Content-Type':'text/event-stream','X-Fixture-Stage':'streaming'}});
}
""")
    chunks = app / "fixtures" / "queue" / "[name]"
    chunks.mkdir(parents=True)
    (chunks / "route.js").write_text("""
export async function GET(request, {params}) {
  const {name} = await params;
  return new Response('void ' + JSON.stringify('/api/queue/' + name) + ';',
    {headers:{'Content-Type':'application/javascript'}});
}
""")
    next_cli = modules / "next" / "dist" / "bin" / "next"
    env = {**os.environ, "NEXT_TELEMETRY_DISABLED": "1"}
    subprocess.run(["node", str(next_cli), "build", "--webpack"], cwd=folder, env=env, timeout=180, check=True)
    return next_cli, env


def stop(process, *, process_group=False):
    if process.poll() is None:
        if process_group:
            os.killpg(process.pid, signal.SIGINT)
        else:
            process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        if process_group:
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
        process.wait()


def compare_extractors(folder, jsluice):
    if jsluice is None:
        return
    analyzer = ROOT / "backend/app/js-analysis.cjs"
    builtin, external = set(), set()
    samples = 0
    for file in (folder / ".next/static/chunks").rglob("*.js"):
        text = file.read_text()
        if "/api/items/" not in text:
            continue
        samples += 1
        extracted = json.loads(subprocess.run(["node", str(analyzer)], input=json.dumps({"text": text, "strings": True}),
                                             capture_output=True, text=True, check=True, timeout=15).stdout)
        builtin.update(urlsplit(item["value"]).path for item in extracted["strings"]
                       if item["value"].startswith("/api/items/"))
        result = subprocess.run([str(jsluice.resolve()), "urls", str(file.resolve())], capture_output=True,
                                text=True, check=True, timeout=15)
        urls = [json.loads(line)["url"] for line in result.stdout.splitlines()]
        external.update(urlsplit(value.replace("EXPR", "{dynamic}")).path for value in urls
                        if value.startswith("/api/items/"))
    assert samples >= 2
    print(json.dumps({"comparisonChunks": samples, "both": sorted(builtin & external),
                      "babelOnly": sorted(builtin - external), "jsluiceOnly": sorted(external - builtin)}), flush=True)


def run(folder, args):
    next_cli, env = build_fixture(folder, args.next_deps)
    compare_extractors(folder, args.jsluice)
    app_port, site_port, other_port = (available_port() for _ in range(3))
    base = f"http://127.0.0.1:{app_port}"
    site = f"http://127.0.0.1:{site_port}"
    config = folder / "chat.toml"
    config.write_text("[server]\nport=8765\n[[projects]]\nid='old-unconfigured-project'\n")

    with ExitStack() as stack:
        def launch(name, cmd, *, child_env=env, process_group=False):
            log = folder / (name + ".log")
            with log.open("w") as output:
                proc = subprocess.Popen(cmd, cwd=folder, env=child_env, stdout=output, stderr=subprocess.STDOUT,
                                        start_new_session=process_group)
            stack.callback(stop, proc, process_group=process_group)
            return proc, log

        app_cmd = [sys.executable, str(ROOT / "start.py"), "--no-browser", "--port", str(app_port)]
        app_path = os.pathsep.join(entry for entry in env["PATH"].split(os.pathsep) if not shutil.which("gori", path=entry))
        assert shutil.which("gori", path=app_path) is None
        app_env = {**env, "PATH": app_path, "WEBMAP_CONFIG": str(config),
                   "WEBMAP_CHROME_PROJECTS": str(folder / "projects")}
        webapp = launch("dashboard", app_cmd, child_env=app_env, process_group=True)
        next_server = launch("next", ["node", str(next_cli), "start", "--hostname", "127.0.0.1", "--port", str(site_port)])
        other = launch("outside", [sys.executable, "-m", "http.server", str(other_port), "--bind", "127.0.0.1"])
        extension = ROOT / "chrome-capture-extension"
        profile = folder / "profile"
        chrome = launch("chrome", [str(args.chrome.resolve()), "--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                                    "--disable-background-networking", "--no-first-run",
                                    "--remote-debugging-address=127.0.0.1",
                                    "--remote-debugging-port=0", f"--user-data-dir={profile}",
                                    f"--disable-extensions-except={extension}",
                                    f"--load-extension={extension}", "about:blank"])
        wait_for(base + "/chrome-map", *webapp)
        reused = subprocess.run(app_cmd, cwd=folder, env=app_env, check=True, capture_output=True, text=True, timeout=10)
        assert f"WebMap {base}/chrome-map" in reused.stdout
        wait_for(site, *next_server)
        wait_for(f"http://127.0.0.1:{other_port}/", *other)
        debug = chrome_debug_url(profile, *chrome)
        wait_for(debug + "/json/version", *chrome)
        subprocess.run(["node", str(HERE / "chrome_map_browser.cjs"), base, site, debug,
                        f"http://127.0.0.1:{other_port}/"], check=True, timeout=180)
        project_databases = list((folder / "projects").glob("*/chrome-map.sqlite3"))
        assert project_databases
        with sqlite3.connect(max(project_databases, key=lambda file: file.stat().st_size)) as db:
            assert db.execute("SELECT 1 FROM chrome_script_bodies WHERE instr(source, ?) > 0 LIMIT 1",
                              ("SYNTHETIC_PRIVATE_314159",)).fetchone()
            raw_http = db.execute("SELECT message FROM chrome_records WHERE instr(message, ?) > 0 LIMIT 1",
                                  ("ARCHIVED_HTTP_LABEL",)).fetchone()
            assert raw_http and all(marker in raw_http[0] for marker in (
                "LOCAL_ONLY_HTTP_QUERY", "LOCAL_ONLY_HTTP_AUTH", "local_only_http_person@example.com",
            ))
        stop(webapp[0], process_group=True)
        restarted = launch("dashboard-restart", app_cmd, child_env=app_env, process_group=True)
        wait_for(base + "/chrome-map", *restarted)
        subprocess.run(["node", str(HERE / "chrome_map_browser.cjs"), base, site, debug,
                        f"http://127.0.0.1:{other_port}/", "restore"], check=True, timeout=50)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--next-deps", type=Path, required=True)
    parser.add_argument("--chrome", type=Path, required=True)
    parser.add_argument("--jsluice", type=Path)
    with tempfile.TemporaryDirectory(prefix="webmap-chrome-map-") as temp:
        run(Path(temp), parser.parse_args())
