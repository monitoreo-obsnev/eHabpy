"""Suggestions, errors and the logs of the app (the page Feedback).

A user suggests a change or reports an error with the anonymous Google Form of the team, the same one as MonitorEO's
(account everest@go.ugr.es: no sign-in, no name, no e-mail and no files; its question Tool has the option eHabitat+),
or with an issue of GitHub (public, needs an account, takes screenshots and the user can follow the answer; templates in
.github/ISSUE_TEMPLATE). Both are filled with what the user wants to do and the version of eHabitat+.

The app keeps its logs in segm_optim/app_logs: jobs.log (each job of the app when it ends: setup.py, run_hft.py,
get_vars_gee.py, the similarity... with its newest lines) and app.log (the errors of the app, with their tracebacks);
each one keeps its newest MAX_BYTES. When something fails, collect() gathers them (and ehabitat.log, the messages of
the app opened without a console on Windows) without their noise and without what would say who the user is (home
folder, user and computer names, e-mail addresses, keys and tokens, the account and project of Earth Engine), with
monitoreo.logs (MonitorEO); the user reads and may edit them, and send() posts them to the form as an error of
eHabitat+, with what the user wrote of it. They can also be copied into an issue of GitHub or saved to a file."""

import contextlib
import datetime as dt
import getpass
import http.client
import os
import platform
import re
import socket
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

from . import paths

LOGS = os.path.join(paths.SEGM, 'app_logs')
JOBS_LOG, APP_LOG = 'jobs.log', 'app.log'
MAX_BYTES = 2 * 2 ** 20  # a log larger than that keeps its newest half
JOB_LINES = 400  # the newest lines of a job that jobs.log keeps

REPOSITORY = 'https://github.com/monitoreo-obsnev/eHabpy'
ISSUE_TEMPLATES = {'error': 'error.yml', 'suggestion': 'suggestion.yml'}
# The anonymous form of MonitorEO (monitoreo.about.FORM) and the ids of its questions (FB_PUBLIC_LOAD_DATA_ of its page)
FORM = 'https://docs.google.com/forms/d/e/1FAIpQLSddJakYhTHL2sVhIQtUX5rC7gYuaAAWYQ4krgFxS3-nzZMg0w/viewform'
FORM_RESPONSE = FORM.rsplit('/', 1)[0] + '/formResponse'
FORM_FIELDS = {'what': 'entry.1894977854', 'tool': 'entry.1706228456', 'version': 'entry.1533130685',
               'description': 'entry.863966158', 'logs': 'entry.1924568814'}
FORM_WHAT = {'error': 'Report an error / Informar de un error', 'suggestion': 'Suggest a change / Sugerir un cambio'}
FORM_TOOL = 'eHabitat+'  # the option of the question Tool (required, without free text)
# bytes of the request to the form at most (urlencoded): it answered HTTP 413 to 32,829 and more (monitoreo.logs)
BODY_BYTES = 30000
LOGS_BYTES = 24000  # of the logs that collect() gathers: the rest is for the description of the user
DESCRIPTION_BYTES = 4000  # of a long description, kept even if the logs are shortened for it
NO_DESCRIPTION = '(Only the logs: the user wrote nothing.)'

try:  # the same cleaning as the logs of MonitorEO
	from monitoreo import logs as _mlogs
except Exception:  # MonitorEO missing or broken (it may be what fails): only the home folder is hidden
	_mlogs = None


def compact(text):
	return _mlogs.compact(text) if _mlogs else text


# without MonitorEO, what would tell who the user is (as monitoreo.logs) and what it is replaced with
_SECRETS = [
	(re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----', re.S), '<private key>'),
	(re.compile(r'\bya29\.[\w.-]+'), '<token>'),
	(re.compile(r'\b1//[\w.-]{20,}'), '<token>'),
	(re.compile(r'\bsk-ant-[\w-]+'), '<key>'),
	(re.compile(r'\bAIza[\w-]{30,}'), '<key>'),
	(re.compile(r'(?i)\b(bearer\s+)[\w.~+/-]+=*'), r'\1<token>'),
	(re.compile(r'(?i)(?<![\w-])((?:access_token|refresh_token|id_token|client_secret|api[_-]?key|password|token|'
	            r'secret|x-token)["\']?\s*[:=]\s*["\']?)[^"\'\s,&}]+'), r'\1<hidden>'),
	(re.compile(r'(?i)([?&](?:t|token|key|access_token|code)=)[^&\s"\'<>]+'), r'\1<hidden>'),
	(re.compile(r'[\w.+-]+@(?![\w-]+\.iam\.gserviceaccount\.com\b)[\w-]+(?:\.[\w-]+)+'), '<email>'),
	(re.compile(r'(?i)((?:/Users/|/home/|[A-Z]:\\{1,2}Users\\{1,2}))[^/\\\s"\']+'), r'\1<user>'),
]
_EE_USER = re.compile(r'\b(users/)[\w.-]+(?=/)')  # the legacy assets of Earth Engine: users/<name>/...
COMMON = {'user', 'users', 'admin', 'root', 'test', 'guest', 'usuario', 'python', 'ehabitat'}


def _fallback_redact(text, hide=()):
	home = os.path.expanduser('~')
	if len(home) > 3:
		for h in sorted({home, home.replace('\\', '/'), home.replace('\\', '\\\\')}, key=len, reverse=True):
			text = text.replace(h, '~')
	for pattern, replacement in _SECRETS:
		text = pattern.sub(replacement, text)
	for value in hide:
		if value and len(str(value)) >= 3:
			text = text.replace(str(value), '<project>')
	names = []
	with contextlib.suppress(Exception):
		names.append((getpass.getuser(), '<user>'))
	with contextlib.suppress(Exception):
		names.append((socket.gethostname().split('.')[0], '<computer>'))
	for name, what in names:
		if name and len(name) >= 4 and name.lower() not in COMMON:
			text = re.sub(rf'(?i)(?<![\w-]){re.escape(name)}(?![\w-])', what, text)
	return text


def redact(text, hide=()):
	"""TEXT without what would tell who the user is (monitoreo.logs.redact, or the same patterns without MonitorEO),
	nor the user names of the legacy assets of Earth Engine (users/<name>/...)."""
	text = _mlogs.redact(text, hide) if _mlogs else _fallback_redact(text, hide)
	return _EE_USER.sub(r'\1<user>', text)


_PROJECT = re.compile(r'(?:--project[ =]|with the project )([a-z][a-z0-9-]{4,28}[a-z0-9])\b')


def projects_in(text):
	"""The projects of Google Cloud (Earth Engine) named in TEXT, e.g. one used before the account was changed."""
	return {m.group(1) for m in _PROJECT.finditer(text or '')}


def size(text):
	"""The bytes of TEXT in the request to the form (urlencoded)."""
	return len(urllib.parse.quote_plus(text))


# Logs ----------------------------------------------------------------------------------------------------------------

def _last_bytes(file, n):
	"""The text of the last N bytes of FILE, from its first whole line on."""
	with open(file, 'rb') as f:
		f.seek(0, os.SEEK_END)
		length = f.tell()
		f.seek(max(length - n, 0))
		text = f.read().decode('utf-8', errors='replace')
	if length > n:
		text = text.split('\n', 1)[1] if '\n' in text else ''
	return text


_write_lock = threading.Lock()  # jobs end in their own threads


def write(name, text, folder=None):
	"""Add TEXT to the log NAME of the app; one larger than MAX_BYTES keeps its newest half first. Never fails (a full
	disk, a folder without permission)."""
	path = os.path.join(folder or LOGS, name)
	with _write_lock, contextlib.suppress(OSError, ValueError):
		os.makedirs(os.path.dirname(path), exist_ok=True)
		if os.path.exists(path) and os.path.getsize(path) > MAX_BYTES:
			kept = _last_bytes(path, MAX_BYTES // 2)
			with open(path, 'w', encoding='utf-8') as f:
				f.write(kept)
		with open(path, 'a', encoding='utf-8', errors='replace') as f:
			f.write(text if text.endswith('\n') else text + '\n')


def _now():
	return dt.datetime.now().isoformat(timespec='seconds')


def record_job(job, folder=None):
	"""Add JOB (jobs.Job), once it ended, to jobs.log: its title, how it ended, how long it took and its newest
	JOB_LINES lines."""
	lines = [l for l in job.lines if l.strip()]
	dropped = job.dropped + max(len(lines) - JOB_LINES, 0)  # the lines before those kept (not counting empty ones)
	took = round((job.ended or job.started) - job.started)
	head = f'===== {_now()} {job.title} [{job.kind}]: {job.state} after {took} s'
	text = '\n'.join([head] + ([f'Error: {job.error}'] if job.error else []) +
	                 ([f'[… {dropped} lines before]'] if dropped else []) + lines[-JOB_LINES:]) + '\n'
	write(JOBS_LOG, text, folder)


def record_error(text, folder=None):
	"""Add an error of the app (TEXT, e.g. a traceback) to app.log."""
	write(APP_LOG, f'===== {_now()}\n{text.rstrip()}\n', folder)


def console_logs():
	"""ehabitat.log: the messages of the app opened without a console (pythonw.exe on Windows, see app/ehabitat.py)."""
	dirs = [os.path.dirname(sys.prefix)] if os.path.basename(sys.prefix) == 'env' else []
	dirs.append(os.path.join(os.path.expanduser('~'), '.ehabitat'))
	return [p for p in (os.path.join(d, 'ehabitat.log') for d in dirs) if os.path.isfile(p)]


# Version -------------------------------------------------------------------------------------------------------------

def version():
	"""The version of eHabitat+: its last release in the changelog of README.md (with + when there are changes
	after it) and the commit of this copy."""
	release = None
	with contextlib.suppress(OSError):
		with open(os.path.join(paths.ROOT, 'README.md'), encoding='utf-8') as f:
			text = f.read()
		log = text[text.find('## Changelog'):] if '## Changelog' in text else ''
		m = re.search(r'^### \[(\d+(?:\.\d+)+)\]', log, re.M)
		if m:
			release = m.group(1) + ('+' if re.search(r'^### Unreleased', log[:m.start()], re.M) else '')
	commit = None
	with contextlib.suppress(Exception):
		from . import updater
		commit = (updater.current().get('commit') or '')[:7] or None
	return ' '.join(p for p in (release, f'({commit})' if commit else None) if p) or 'unknown'


# Links ---------------------------------------------------------------------------------------------------------------

def links(kind='error', ver=None):
	"""Where to report an error (KIND 'error') or suggest a change ('suggestion'): {'form': the anonymous form, 'issue':
	a new issue of GitHub with its template}, both filled with KIND and the version."""
	if kind not in FORM_WHAT:
		raise ValueError(f'unknown kind {kind}')
	ver = ver or version()
	form = {'usp': 'pp_url', FORM_FIELDS['what']: FORM_WHAT[kind], FORM_FIELDS['tool']: FORM_TOOL,
	        FORM_FIELDS['version']: ver}
	issue = {'template': ISSUE_TEMPLATES[kind], 'version': ver}
	return {'form': FORM + '?' + urllib.parse.urlencode(form),
	        'issue': REPOSITORY + '/issues/new?' + urllib.parse.urlencode(issue)}


# Collect and send ----------------------------------------------------------------------------------------------------

def _newest(text, most):
	"""The newest whole lines of TEXT that take at most MOST bytes in the form."""
	if _mlogs and hasattr(_mlogs, '_newest'):
		return _mlogs._newest(text, most)
	lines = text.splitlines(keepends=True)
	out, used = [], 0
	for line in reversed(lines):
		used += size(line)
		if used > most:
			if not out:  # a last line too long alone: its end
				while line and size(line) > most:
					line = line[max(1, (len(line) - most) // 3):]
				out.append(line)
			break
		out.append(line)
	return ''.join(reversed(out))


def collect(extra=None, hide=(), folder=None, max_bytes=LOGS_BYTES):
	"""What "Send the logs" shows the user and sends: eHabitat+ and its version, the system, EXTRA ({name: value}, e.g.
	the versions of GRASS and R) and the newest lines of each log of the app without their noise, in at most MAX_BYTES
	bytes of the request to the form, without what would say who the user is (redact, with HIDE)."""
	head = [f'Logs of the eHabitat+ desktop app {version()}', f'Collected: {_now()}',
	        f'System: {platform.platform()}; Python {platform.python_version()}']
	head += [f'{k}: {v}' for k, v in (extra or {}).items()]
	text = redact('\n'.join(head) + '\n', hide)
	files = [(n, os.path.join(folder or LOGS, n)) for n in (JOBS_LOG, APP_LOG)] + \
		([(os.path.basename(p), p) for p in console_logs()] if folder is None else [])
	files = [(n, p) for n, p in files if os.path.isfile(p) and os.path.getsize(p)]
	if not files:
		return text + '\n(There is no log of eHabitat+ on this computer yet.)\n'
	raw = [(name, compact(_last_bytes(p, MAX_BYTES))) for name, p in files]
	hide = list(hide) + sorted(set().union(*(projects_in(part) for _, part in raw)) - set(hide))
	parts = []
	for name, part in raw:
		if len(part) > 4 * max_bytes:  # only its end that may fit is redacted
			part = part[-4 * max_bytes:].split('\n', 1)[-1]
		parts.append((name, redact(part, hide)))
	left = max_bytes - size(text)
	for i, (name, part) in enumerate(sorted(parts, key=lambda f: size(f[1]))):  # the smallest first: the rest to others
		title = f'\n== {name} (its newest lines) ==\n'
		section = title + _newest(part, left // (len(parts) - i) - size(title))
		text += section
		left -= size(section)
	return text


def _start(text, most):
	"""The start of TEXT that takes at most MOST bytes in the form."""
	used = 0
	for i, c in enumerate(text):
		used += size(c)
		if used > most:
			return text[:i]
	return text


def send(text, description='', timeout=30):
	"""Send the logs TEXT (as the user saw and maybe edited them) to the anonymous form as an error of eHabitat+, with
	DESCRIPTION (what the user wrote of it), in a request of at most BODY_BYTES: the description keeps at least
	DESCRIPTION_BYTES, the logs their first lines (the version and the system) and their newest ones. RuntimeError,
	with what to do instead, if the form does not take them."""
	text = (text or '').strip()
	if not text:
		raise ValueError('there are no logs to send')
	description = (description or '').strip() or NO_DESCRIPTION
	data = {FORM_FIELDS['what']: FORM_WHAT['error'], FORM_FIELDS['tool']: FORM_TOOL,
	        FORM_FIELDS['version']: version(), FORM_FIELDS['description']: '', FORM_FIELDS['logs']: ''}
	room = BODY_BYTES - len(urllib.parse.urlencode(data))  # for the description and the logs
	most = room - min(size(description), DESCRIPTION_BYTES)
	if size(text) > most:
		head = text.split('\n\n', 1)[0] + '\n'
		head = head if size(head) <= most // 4 else ''
		gap = '[…]\n'
		text = head + gap + _newest(text[len(head):], most - size(head) - size(gap))
	if size(description) > room - size(text):
		gap = ' […]'
		description = _start(description, room - size(text) - size(gap)) + gap
	data[FORM_FIELDS['description']], data[FORM_FIELDS['logs']] = description, text
	request = urllib.request.Request(FORM_RESPONSE, data=urllib.parse.urlencode(data).encode('utf-8'),
	                                 headers={'User-Agent': 'ehabitat',
	                                          'Content-Type': 'application/x-www-form-urlencoded'})
	instead = 'copy them into an issue of GitHub or save them and use the anonymous form instead'
	try:
		with urllib.request.urlopen(request, timeout=timeout) as r:  # nosec B310: the https address of the form
			final = r.geturl()
	except urllib.error.HTTPError as e:  # before OSError: an HTTPError is an OSError too
		raise RuntimeError(f'The form did not take the logs (HTTP {e.code}): {instead}') from None
	except (OSError, http.client.HTTPException) as e:  # no network, a timeout
		raise RuntimeError(f'The logs could not be sent ({e}): check the connection, or {instead}') from None
	if 'closedform' in (final or ''):
		raise RuntimeError(f'The form does not take answers now: {instead}')
	return {'sent': size(text), 'description': description != NO_DESCRIPTION}


def save(text, path):
	"""Write the logs TEXT (as the user saw and maybe edited them) to PATH."""
	if not path:
		raise ValueError('no file chosen')
	with open(path, 'w', encoding='utf-8') as f:
		f.write((text or '').rstrip('\n') + '\n')
	return path
