const { spawn } = require('node:child_process');
const { existsSync } = require('node:fs');
const path = require('node:path');

const projectDir = __dirname;
const venvPython = path.join(projectDir, '.venv', 'Scripts', 'python.exe');
const pythonCmd = existsSync(venvPython) ? venvPython : 'python';

const args = ['app.py'];
const child = spawn(pythonCmd, args, {
	stdio: 'inherit',
	cwd: projectDir,
	shell: process.platform === 'win32'
});

child.on('exit', (code) => process.exit(code ?? 0));
