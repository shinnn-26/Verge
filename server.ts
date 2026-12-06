/**
 * HTTP proxy & process supervisor bridging port 3000 to Verge's FastAPI backend (port 8001).
 * Binds port 3000 immediately while ensuring Python dependencies are available and
 * supervising the FastAPI worker cleanly.
 */

import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import express from 'express';

const PUBLIC_PORT = Number(process.env.PORT || 3000);
const FASTAPI_PORT = 8001;
const ROOT = process.cwd();
const STATIC_DIR = path.join(ROOT, 'web', 'static');

let pyChild: ChildProcess | null = null;
let fastApiOnline = false;
let bootstrapError: string | null = null;
let shuttingDown = false;

function getVenvPython(): string {
  return path.join(ROOT, '.venv', 'bin', 'python');
}

function hasRequiredPythonDeps(pythonBin: string): boolean {
  if (pythonBin.includes(path.sep) && !fs.existsSync(pythonBin)) {
    return false;
  }
  const probe = spawnSync(pythonBin, ['-c', 'import fastapi, uvicorn, jwt'], {
    cwd: ROOT,
    stdio: 'ignore',
  });
  return probe.status === 0;
}

function runCommandAsync(cmd: string, args: string[]): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn(cmd, args, {
      cwd: ROOT,
      env: { ...process.env, PYTHONUNBUFFERED: '1' },
      stdio: 'inherit',
    });
    child.on('error', reject);
    child.on('exit', (code) => {
      if (code === 0) resolve();
      else reject(new Error(`${cmd} ${args.join(' ')} exited with code ${code}`));
    });
  });
}

async function ensurePythonEnvironment(): Promise<string> {
  const venvPy = getVenvPython();
  if (hasRequiredPythonDeps(venvPy)) {
    return venvPy;
  }
  if (hasRequiredPythonDeps('python3')) {
    return 'python3';
  }

  console.log('[server.ts] Python dependencies missing; bootstrapping .venv...');
  const venvDir = path.join(ROOT, '.venv');
  if (!fs.existsSync(venvPy)) {
    fs.rmSync(venvDir, { recursive: true, force: true });
    try {
      await runCommandAsync('python3', ['-m', 'venv', '.venv']);
    } catch {
      fs.rmSync(venvDir, { recursive: true, force: true });
      await runCommandAsync('python3', ['-m', 'venv', '--without-pip', '.venv']);
    }
  }

  const venvPip = path.join(ROOT, '.venv', 'bin', 'pip');
  if (!fs.existsSync(venvPip)) {
    const getPipPath = '/tmp/get-pip.py';
    await runCommandAsync('curl', ['-fsSL', 'https://bootstrap.pypa.io/get-pip.py', '-o', getPipPath]);
    await runCommandAsync(venvPy, [getPipPath, '-q']);
    try {
      fs.unlinkSync(getPipPath);
    } catch {
      // ignore temp cleanup failure
    }
  }

  await runCommandAsync(venvPip, ['install', '-q', '-r', 'requirements.txt']);
  if (!hasRequiredPythonDeps(venvPy)) {
    throw new Error('Python environment bootstrapped, but fastapi/uvicorn are still unavailable.');
  }
  return venvPy;
}

function probeFastApiHealth(): Promise<boolean> {
  return new Promise((resolve) => {
    const req = http.get(`http://127.0.0.1:${FASTAPI_PORT}/api/health`, (res) => {
      res.resume();
      resolve(res.statusCode === 200);
    });
    req.on('error', () => resolve(false));
    req.setTimeout(1000, () => {
      req.destroy();
      resolve(false);
    });
  });
}

async function waitForFastApi(timeoutMs = 30000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await probeFastApiHealth()) {
      fastApiOnline = true;
      bootstrapError = null;
      return;
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error('Verge FastAPI server did not become ready in time.');
}

async function launchFastApiSupervisor(): Promise<void> {
  try {
    if (await probeFastApiHealth()) {
      fastApiOnline = true;
      bootstrapError = null;
      return;
    }

    const pythonBin = await ensurePythonEnvironment();
    if (shuttingDown) return;

    const child = spawn(
      pythonBin,
      ['-m', 'uvicorn', 'web.api:app', '--host', '127.0.0.1', '--port', String(FASTAPI_PORT)],
      {
        cwd: ROOT,
        env: {
          ...process.env,
          LLM_PROVIDER: process.env.LLM_PROVIDER || 'cached',
          PYTHONUNBUFFERED: '1',
        },
        stdio: 'inherit',
      },
    );
    pyChild = child;

    child.on('exit', (code) => {
      fastApiOnline = false;
      pyChild = null;
      if (!shuttingDown) {
        console.error(`[server.ts] FastAPI exited with code ${code}; restarting in 2s...`);
        setTimeout(() => {
          if (!shuttingDown) {
            void launchFastApiSupervisor();
          }
        }, 2000);
      }
    });

    await waitForFastApi();
    console.log(`[server.ts] Verge backend ready on http://127.0.0.1:${FASTAPI_PORT}`);
  } catch (err) {
    bootstrapError = err instanceof Error ? err.message : String(err);
    console.error('[server.ts] Verge backend startup error:', bootstrapError);
    if (!shuttingDown) {
      setTimeout(() => {
        if (!shuttingDown && !fastApiOnline) {
          void launchFastApiSupervisor();
        }
      }, 3000);
    }
  }
}

async function waitUntilReady(maxWaitMs = 20000): Promise<boolean> {
  if (fastApiOnline) return true;
  const deadline = Date.now() + maxWaitMs;
  while (Date.now() < deadline) {
    if (fastApiOnline) return true;
    await new Promise((r) => setTimeout(r, 200));
  }
  return fastApiOnline;
}

function main(): void {
  const cleanup = () => {
    shuttingDown = true;
    if (pyChild && !pyChild.killed) {
      pyChild.kill('SIGTERM');
    }
  };
  process.on('SIGINT', () => {
    cleanup();
    process.exit(0);
  });
  process.on('SIGTERM', () => {
    cleanup();
    process.exit(0);
  });

  const app = express();

  if (fs.existsSync(STATIC_DIR)) {
    app.use('/static', express.static(STATIC_DIR));
  }

  app.use(async (req, res) => {
    if (!fastApiOnline) {
      if (req.path === '/api/health') {
        res.status(200).json({ ok: true, health: 'starting', warming_up: true, error: bootstrapError });
        return;
      }
      if (req.path === '/' && fs.existsSync(path.join(STATIC_DIR, 'index.html'))) {
        res.sendFile(path.join(STATIC_DIR, 'index.html'));
        return;
      }
      const ready = await waitUntilReady(15000);
      if (!ready) {
        res.status(503).json({
          error: 'Verge backend is still initializing',
          detail: bootstrapError || 'Bootstrapping Python runtime...',
        });
        return;
      }
    }

    const proxyReq = http.request(
      {
        hostname: '127.0.0.1',
        port: FASTAPI_PORT,
        path: req.originalUrl,
        method: req.method,
        headers: {
          ...req.headers,
          host: `127.0.0.1:${FASTAPI_PORT}`,
        },
      },
      (proxyRes) => {
        res.writeHead(proxyRes.statusCode || 502, proxyRes.headers);
        proxyRes.pipe(res);
      },
    );
    proxyReq.on('error', (err) => {
      fastApiOnline = false;
      if (!res.headersSent) {
        res.status(502).json({ error: 'Verge upstream unavailable', detail: err.message });
      }
    });
    req.pipe(proxyReq);
  });

  app.listen(PUBLIC_PORT, '0.0.0.0', () => {
    console.log(`Verge server listening on http://localhost:${PUBLIC_PORT}`);
    void launchFastApiSupervisor();
  });
}

main();
