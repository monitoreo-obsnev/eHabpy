#### eHabitat+: test of the page Feedback of the app (app/ehabitat_app/feedback.py)
#### License: CC BY-SA 3.0
"""
Checks the logs of the app (jobs.log and app.log: written when a job ends or the app fails, trimmed to their newest
half when too large), what "Send the logs" gathers (the version, the system, the newest lines of each log, without the
home folder, e-mail addresses, tokens and the Earth Engine project of the user, within the size the form takes), the
links to the anonymous form and to the issues of GitHub, and what is sent to the form (faked here: the real form is
only reached by hand).

    cd segm_optim && python -s tests/test_feedback.py
"""

import os
import shutil
import sys
import tempfile
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))  # segm_optim
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), 'app'))  # ehabitat_app

from ehabitat_app import feedback, jobs  # noqa: E402

HOME = os.path.expanduser('~')
TOKEN = 'ya29.' + 'a0Fake' * 6  # a fake OAuth token, built here so that no scanner takes this file for a leak


def test_logs(d):
	# a job that failed: its title, how it ended and its newest lines
	job = jobs.Job('model', 'HFT mapping')
	for i in range(feedback.JOB_LINES + 50):
		job.say(f'line {i}')
	job.say(f'Error reading {HOME}/eHabpy/inVars/set/b.tif')
	job.finish('failed', 'setup.py failed (exit code 1): see the messages above')
	feedback.record_job(job, d)
	text = open(os.path.join(d, feedback.JOBS_LOG), encoding='utf-8').read()
	assert 'HFT mapping [model]: failed after' in text and 'Error: setup.py failed' in text, text[:300]
	assert 'line 0\n' not in text and f'line {feedback.JOB_LINES + 49}' in text and '[… 51 lines before]' in text
	# an error of the app, and a log larger than MAX_BYTES keeps its newest half
	feedback.record_error(f'Traceback (most recent call last):\n  token={TOKEN} user@example.org', d)
	big = os.path.join(d, 'big.log')
	with open(big, 'w') as f:
		f.write('x' * 99 + '\n' * 1)
		f.write(('y' * 99 + '\n') * (feedback.MAX_BYTES // 100 + 10))
	feedback.write('big.log', 'newest', d)
	assert os.path.getsize(big) <= feedback.MAX_BYTES // 2 + 100 and open(big).read().endswith('newest\n')
	print('test_logs: OK')


def test_collect(d):
	text = feedback.collect({'GRASS GIS': '8.5.0'}, hide=['ee-someone-project'], folder=d)
	assert text.startswith('Logs of the eHabitat+ desktop app ') and 'GRASS GIS: 8.5.0' in text, text[:300]
	assert '== jobs.log' in text and '== app.log' in text
	assert HOME not in text and '~/eHabpy/inVars/set/b.tif' in text
	assert TOKEN not in text and 'user@example.org' not in text and '<email>' in text
	assert feedback.size(text) <= feedback.LOGS_BYTES, feedback.size(text)
	# a large log: only its newest lines, within the size
	feedback.write(feedback.JOBS_LOG, '\n'.join(f'ee-someone-project step {i} ' + 'z' * 80 for i in range(3000)), d)
	text = feedback.collect(hide=['ee-someone-project'], folder=d)
	assert feedback.size(text) <= feedback.LOGS_BYTES and 'step 2999' in text and 'ee-someone-project' not in text
	# a project of Earth Engine used before (no longer in the settings), and a legacy asset with the user name
	feedback.write(feedback.JOBS_LOG, 'Connecting to Earth Engine with the project ee-old-project\n'
	               '>>> python get_vars_gee.py --project ee-old-project\nusers/someone/my_area', d)
	text = feedback.collect(folder=d)
	assert 'ee-old-project' not in text and 'users/<user>/my_area' in text, text[-300:]
	# without MonitorEO: the same cleaning
	real = feedback._mlogs
	feedback._mlogs = None
	try:
		dirty = (f'{HOME}/x C:\\\\Users\\\\Someone\\\\y /home/other/z token={TOKEN} Bearer {TOKEN} a@b.org '
		         'AIza' + 'Fake' * 9 + ' ee-proj-1234')
		clean = feedback.redact(dirty, ['ee-proj-1234'])
		for bad in (HOME, 'Someone', 'other', TOKEN, 'a@b.org', 'AIza', 'ee-proj-1234'):
			assert bad not in clean, (bad, clean)
		user = feedback.getpass.getuser()
		if len(user) >= 4 and user.lower() not in feedback.COMMON:
			assert user not in feedback.redact(f'ran by {user}')
		# a last line too long alone keeps its end
		assert feedback._newest('a\n' + 'b' * 5000 + 'END', 1000).endswith('END')
	finally:
		feedback._mlogs = real
	empty = tempfile.mkdtemp(dir=d)
	assert 'There is no log of eHabitat+' in feedback.collect(folder=empty)
	print('test_collect: OK')


def test_links():
	v = feedback.version()
	assert v and v != 'unknown', v
	l = feedback.links('error', '1.6.16 (abc1234)')
	q = urllib.parse.parse_qs(urllib.parse.urlsplit(l['form']).query)
	assert feedback.FORM_TOOL == 'eHabitat+' and q[feedback.FORM_FIELDS['tool']] == [feedback.FORM_TOOL] and q[feedback.FORM_FIELDS['version']] == ['1.6.16 (abc1234)']
	assert q[feedback.FORM_FIELDS['what']] == [feedback.FORM_WHAT['error']]
	assert l['issue'].startswith(feedback.REPOSITORY + '/issues/new?template=error.yml&version=1.6.16')
	assert 'template=suggestion.yml' in feedback.links('suggestion')['issue']
	for name in feedback.ISSUE_TEMPLATES.values():  # the templates the links name
		assert os.path.isfile(os.path.join(os.path.dirname(os.path.dirname(HERE)), '.github', 'ISSUE_TEMPLATE', name))
	print('test_links: OK')


class _Answer:
	def __init__(self, url):
		self.url = url

	def __enter__(self):
		return self

	def __exit__(self, *a):
		return False

	def geturl(self):
		return self.url


def test_send():
	sent = []

	def fake(request, timeout=None):
		sent.append(request)
		return _Answer(feedback.FORM_RESPONSE)
	real = feedback.urllib.request.urlopen
	feedback.urllib.request.urlopen = fake
	try:
		logs = 'Logs of the eHabitat+ desktop app 1.6.16\nSystem: x\n\n' + '\n'.join(f'line {i} ' + 'w' * 90 for i in range(2000))
		feedback.send(logs, 'It stopped ' + 'ñ' * 3000)
		body = sent[-1].data
		assert len(body) <= feedback.BODY_BYTES, len(body)
		data = urllib.parse.parse_qs(body.decode())
		assert data[feedback.FORM_FIELDS['tool']] == [feedback.FORM_TOOL]
		assert data[feedback.FORM_FIELDS['what']] == [feedback.FORM_WHAT['error']]
		got = data[feedback.FORM_FIELDS['logs']][0]
		assert got.startswith('Logs of the eHabitat+ desktop app') and 'line 1999' in got and '[…]' in got
		assert data[feedback.FORM_FIELDS['description']][0].startswith('It stopped ñ')
		feedback.send('short logs')
		data = urllib.parse.parse_qs(sent[-1].data.decode())
		assert data[feedback.FORM_FIELDS['description']] == [feedback.NO_DESCRIPTION]
		try:
			feedback.send('   ')
			raise AssertionError('empty logs sent')
		except ValueError:
			pass
		feedback.urllib.request.urlopen = lambda r, timeout=None: _Answer(feedback.FORM.replace('viewform', 'closedform'))
		try:
			feedback.send('logs')
			raise AssertionError('a closed form took the logs')
		except RuntimeError as e:
			assert 'does not take answers' in str(e)
	finally:
		feedback.urllib.request.urlopen = real
	print('test_send: OK')


def test_job_recorded(d):
	"""A job of the app is written to jobs.log when it ends."""
	real = feedback.LOGS
	feedback.LOGS = d
	try:
		job = jobs.start_function('test', 'A test job', lambda j: j.say('working'))
		for _ in range(100):
			if job.state != 'running' and os.path.isfile(os.path.join(d, feedback.JOBS_LOG)):
				break
			time.sleep(0.05)
		time.sleep(0.1)
		text = open(os.path.join(d, feedback.JOBS_LOG), encoding='utf-8').read()
		assert 'A test job [test]: done' in text and 'working' in text, text
	finally:
		feedback.LOGS = real
	print('test_job_recorded: OK')


if __name__ == '__main__':
	tmp = tempfile.mkdtemp()
	try:
		test_logs(tmp)
		test_collect(tmp)
		test_links()
		test_send()
		test_job_recorded(tempfile.mkdtemp(dir=tmp))
	finally:
		shutil.rmtree(tmp, ignore_errors=True)
	print('All the tests passed')
