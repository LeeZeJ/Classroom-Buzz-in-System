import eventlet
eventlet.monkey_patch()

import warnings
warnings.filterwarnings('ignore', category=DeprecationWarning, module='eventlet')

from flask import Flask, render_template, request
from flask_socketio import SocketIO, emit
import json
import time
import random
import os
import re
import socket
import secrets
from pathlib import Path

app = Flask(__name__)
BASE_DIR = Path(__file__).resolve().parent
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY') or secrets.token_hex(32)
socketio = SocketIO(app, async_mode='eventlet', cors_allowed_origins='*')

# ========== 加载学生名单 ==========
STUDENTS_FILE = BASE_DIR / os.environ.get('STUDENTS_FILE', 'students.json')
with open(STUDENTS_FILE, 'r', encoding='utf-8') as f:
    students_data = json.load(f)

# 建立学号到姓名的映射
STUDENT_MAP = {s['id']: s['name'] for s in students_data}
QUESTION_BANKS = {
    'bank1': {'label': 'Session 1', 'file': 'session 1.txt'},
    'session2': {'label': 'Session 2', 'file': 'session 2.txt'},
    'session3': {'label': 'Session 3', 'file': 'session 3.txt'},
}
DEFAULT_BANK_FILE = 'session 1.txt'

ADMIN_ID = os.environ.get('ADMIN_ID', 'A001')  # 管理员账号，可用环境变量覆盖
# ========== 游戏状态 ==========
game_state = {
    'round_state': 'idle',       # idle | waiting | active | judging
    'round_number': 0,
    'round_start_time': None,    # 按钮变绿的时间戳 (ms)
    'mode': 'reaction',          # 'reaction' | 'clicker'
    'responses': [],             # [{student_id, name, nickname, reaction_time_ms, click_count}]
    'current_responder_index': 0,
    'total_scores': {},          # {student_id: score}
    'round_history': [],         # [{round_number, responses, scorer_name, scorer_id, mode}]
    'connected_users': {},       # {sid: {student_id, name, is_admin}}
    'nicknames': {},             # {student_id: nickname}
    'question_bank': [],
    'question_bank_name': '',
    'current_question_index': 0,
    'current_question': None,
    'question_revealed': False,
    'question_hint_revealed': False,
    'question_score': 5,
    'question_attempts': [],
    'answer_mode': None,
    'first_responder_id': None,
    'blank_live_answer': '',
    'disqualified_students': set(),
    'account_passwords': {},
    'click_counts': {},          # {student_id: count} 用于连点模式实时计数
}


def get_user(sid):
    return game_state['connected_users'].get(sid)


def _read_text_file(path):
    for encoding in ('utf-8-sig', 'utf-8', 'gb18030'):
        try:
            with open(path, 'r', encoding=encoding) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        return f.read()


def _clean_markdown_text(text):
    text = re.sub(r'^\s*[>*-]\s*', '', text.strip())
    text = re.sub(r'\*\*|__|`', '', text)
    return text.strip()


def _parse_question_bank(text, bank_name=''):
    chunks = re.split(r'(?m)^\s*---\s*$', text)
    questions = []
    for chunk in chunks:
        lines = [line.rstrip() for line in chunk.splitlines() if line.strip()]
        if not lines:
            continue

        title = ''
        prompt_lines = []
        options = []
        hint_lines = []
        answer = ''
        in_hint = False
        has_question_heading = False

        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue

            title_match = re.match(r'^#{1,6}\s*(.+?)\s*$', line)
            if title_match:
                title = _clean_markdown_text(title_match.group(1))
                has_question_heading = True
                continue

            markdown_answer_match = re.match(
                r'^[*\-\s]*\*\*(?:正确答案|答案|answer)\s*[:：]?\*\*\s*[:：]?\s*(.+)$',
                line,
                re.I,
            )
            if markdown_answer_match and not re.match(r'^[*\-\s]*[A-Da-d][\.\uff0e銆?]', line):
                answer = _clean_markdown_text(markdown_answer_match.group(1))
                continue

            answer_match = re.search(r'(?:正确答案|答案|answer)[^A-Za-z0-9\u4e00-\u9fff]*([A-Da-d]|.+)$', line, re.I)
            if answer_match:
                answer = _clean_markdown_text(answer_match.group(1))
                continue

            option_match = re.match(r'^[*\-\s]*([A-Da-d])[\.\uff0e銆?]\s*(.+)$', line)
            if option_match:
                options.append({
                    'key': option_match.group(1).upper(),
                    'text': _clean_markdown_text(option_match.group(2)),
                })
                in_hint = False
                continue

            if line.startswith('>') or '提示' in line or re.search(r'\bhint\b', line, re.I):
                hint_lines.append(_clean_markdown_text(line))
                in_hint = True
                continue

            if in_hint:
                hint_lines.append(_clean_markdown_text(line))
            else:
                prompt_lines.append(_clean_markdown_text(line))

        qtype = 'choice' if options else 'blank'
        if qtype == 'blank' and not has_question_heading:
            continue
        if not answer and options:
            # Some markdown exports split the answer marker and letter awkwardly.
            answer_line = next((l for l in lines if '答案' in l or re.search(r'\banswer\b', l, re.I)), '')
            letter_match = re.search(r'\b([A-Da-d])\b', answer_line)
            if letter_match:
                answer = letter_match.group(1).upper()

        if not answer:
            continue

        question_number = title or str(len(questions) + 1)
        choice_answer = answer.strip().upper() if qtype == 'choice' else ''
        choice_answer_text = ''
        if choice_answer:
            choice_answer_text = next((opt['text'] for opt in options if opt['key'] == choice_answer), '')
        prompt = '\n'.join([p for p in prompt_lines if p]).strip()
        questions.append({
            'id': str(len(questions) + 1),
            'number': question_number,
            'type': qtype,
            'prompt': prompt,
            'options': options,
            'hint': '\n'.join([h for h in hint_lines if h]).strip(),
            'answer': choice_answer if qtype == 'choice' else answer.strip(),
            'blank_answer': choice_answer_text or answer.strip(),
            'bank_name': bank_name,
        })
    return questions


def _public_question(question):
    if not question:
        return None
    return {
        'id': question.get('id'),
        'number': question.get('number'),
        'type': question.get('type'),
        'prompt': question.get('prompt', ''),
        'options': question.get('options', []),
        'hint': question.get('hint', '') if game_state.get('question_hint_revealed') else '',
    }


def _current_responder():
    idx = game_state['current_responder_index']
    if idx < 0 or idx >= len(game_state['responses']):
        return None
    return game_state['responses'][idx]


def _public_question_state():
    responder = _current_responder()
    return {
        'bank_name': game_state.get('question_bank_name', ''),
        'total': len(game_state.get('question_bank', [])),
        'index': game_state.get('current_question_index', 0),
        'has_bank': bool(game_state.get('question_bank')),
        'question': _public_question(game_state.get('current_question')) if game_state.get('question_revealed') else None,
        'revealed': game_state.get('question_revealed', False),
        'hint_revealed': game_state.get('question_hint_revealed', False),
        'score': game_state.get('question_score', 5),
        'attempts': game_state.get('question_attempts', []),
        'current_responder': responder,
        'answer_mode': game_state.get('answer_mode'),
        'first_responder_id': game_state.get('first_responder_id'),
        'blank_live_answer': game_state.get('blank_live_answer', ''),
    }


def _normalize_answer(value):
    value = str(value or '').strip().upper()
    return re.sub(r'[^0-9A-Z\u4e00-\u9fff]+', '', value)


def _advance_question():
    if not game_state.get('question_bank'):
        game_state['current_question'] = None
        game_state['question_revealed'] = False
        return
    next_index = game_state.get('current_question_index', 0) + 1
    if next_index >= len(game_state['question_bank']):
        next_index = 0
    game_state['current_question_index'] = next_index
    game_state['current_question'] = None
    game_state['question_revealed'] = False
    game_state['question_hint_revealed'] = False
    game_state['question_score'] = 5
    game_state['question_attempts'] = []
    game_state['answer_mode'] = None
    game_state['first_responder_id'] = None
    game_state['blank_live_answer'] = ''


def _reveal_current_question():
    bank = game_state.get('question_bank', [])
    if not bank:
        game_state['current_question'] = None
        game_state['question_revealed'] = False
        return
    idx = game_state.get('current_question_index', 0)
    if idx < 0 or idx >= len(bank):
        idx = 0
        game_state['current_question_index'] = 0
    game_state['current_question'] = bank[idx]
    game_state['question_revealed'] = True
    game_state['question_hint_revealed'] = False
    game_state['question_score'] = 5
    game_state['question_attempts'] = []
    game_state['answer_mode'] = None
    game_state['first_responder_id'] = _current_responder().get('student_id') if _current_responder() else None
    game_state['blank_live_answer'] = ''


def broadcast_state():
    """Broadcast full state to clients."""
    socketio.emit('full_state', {
        'round_state': game_state['round_state'],
        'mode': game_state['mode'],
        'responses': game_state['responses'],
        'current_responder_index': game_state['current_responder_index'],
        'total_scores': game_state['total_scores'],
        'round_history': game_state['round_history'],
        'nicknames': game_state['nicknames'],
        'click_counts': game_state.get('click_counts', {}),
        'disqualified_students': list(game_state.get('disqualified_students', set())),
        'question_state': _public_question_state(),
    })


def make_leaderboard():
    """Build total-score leaderboard."""
    scores = game_state['total_scores']
    board = []
    for sid, score in scores.items():
        name = STUDENT_MAP.get(sid, '鏈煡')
        board.append({'student_id': sid, 'name': name, 'score': score})
    board.sort(key=lambda x: x['score'], reverse=True)
    return board


# ========== HTTP 璺敱 ==========
@app.route('/')
def index():
    import json as _json
    return render_template('index.html',
                           students=students_data,
                           student_map_json=_json.dumps(STUDENT_MAP, ensure_ascii=False))


# ========== WebSocket 浜嬩欢 ==========
@socketio.on('connect')
def on_connect():
    emit('connected')
    _broadcast_online_count()


@socketio.on('ping')
def on_ping(data):
    """Echo client timestamp for latency calculation."""
    emit('pong', {'client_time': data.get('client_time', 0), 'server_time': int(time.time() * 1000)})


def _broadcast_online_count():
    socketio.emit('online_count', {'count': len(game_state['connected_users'])})


@socketio.on('login')
def on_login(data):
    student_id = str(data.get('student_id', '')).strip()
    password = str(data.get('password', '')).strip()

    if student_id not in STUDENT_MAP:
        emit('login_error', {'message': '学号不存在，请重新输入'})
        return

    if not password:
        emit('login_error', {'message': '请输入登录密码'})
        return

    name = STUDENT_MAP[student_id]
    is_admin = (student_id == ADMIN_ID)
    account_passwords = game_state.setdefault('account_passwords', {})
    if student_id not in account_passwords:
        account_passwords[student_id] = password
    elif account_passwords[student_id] != password:
        emit('login_error', {'message': '密码不正确，不能顶掉已登录账号'})
        return

    for sid, u in list(game_state['connected_users'].items()):
        if u['student_id'] == student_id and sid != request.sid:
            socketio.emit('kicked', {'message': '你的账号在其他地方登录了'}, room=sid)
            del game_state['connected_users'][sid]

    game_state['connected_users'][request.sid] = {
        'student_id': student_id,
        'name': name,
        'is_admin': is_admin
    }

    if student_id not in game_state['total_scores']:
        game_state['total_scores'][student_id] = 0

    emit('login_success', {
        'student_id': student_id,
        'name': name,
        'is_admin': is_admin,
    })
    broadcast_state()
    _broadcast_online_count()


@socketio.on('disconnect')
def on_disconnect():
    if request.sid in game_state['connected_users']:
        del game_state['connected_users'][request.sid]
    _broadcast_online_count()


@socketio.on('set_nickname')
def on_set_nickname(data):
    user = get_user(request.sid)
    if not user:
        emit('error', {'message': '请先登录'})
        return

    nickname = str(data.get('nickname', '')).strip()
    student_id = user['student_id']

    if nickname:
        game_state['nicknames'][student_id] = nickname
    else:
        # 空昵称则删除
        game_state['nicknames'].pop(student_id, None)

    # 同步给所有客户端
    socketio.emit('nicknames_update', {'nicknames': game_state['nicknames']})


@socketio.on('load_question_bank')
def on_load_question_bank(data=None):
    user = get_user(request.sid)
    if not user or not user['is_admin']:
        emit('error', {'message': '仅管理员可加载题库'})
        return

    bank_key = str((data or {}).get('bank_key', 'bank1'))
    bank = QUESTION_BANKS.get(bank_key, QUESTION_BANKS['bank1'])
    filename = bank['file']
    bank_label = bank['label']

    path = BASE_DIR / filename
    if not os.path.exists(path):
        emit('error', {'message': f'找不到题库文件：{filename}'})
        return

    try:
        questions = _parse_question_bank(_read_text_file(path), bank_label)
    except Exception as exc:
        emit('error', {'message': f'题库读取失败：{exc}'})
        return

    if not questions:
        emit('error', {'message': '题库里没有解析到带答案的题目'})
        return

    game_state['question_bank'] = questions
    game_state['question_bank_name'] = bank_label
    game_state['current_question_index'] = 0
    game_state['current_question'] = None
    game_state['question_revealed'] = False
    game_state['question_hint_revealed'] = False
    game_state['question_score'] = 5
    game_state['question_attempts'] = []
    game_state['answer_mode'] = None
    game_state['first_responder_id'] = None
    game_state['blank_live_answer'] = ''
    broadcast_state()
    emit('question_bank_loaded', {
        'name': bank_label,
        'total': len(questions),
    })


@socketio.on('start_round')
def on_start_round(data=None):
    user = get_user(request.sid)
    if not user or not user['is_admin']:
        emit('error', {'message': '仅管理员可发起抢答'})
        return

    if game_state['round_state'] != 'idle':
        emit('error', {'message': '当前有正在进行的抢答，请等待结束'})
        return

    if data is None:
        data = {}
    mode = data.get('mode', 'reaction')
    if mode not in ('reaction', 'clicker'):
        mode = 'reaction'

    game_state['mode'] = mode
    game_state['round_state'] = 'waiting'
    game_state['round_number'] += 1
    game_state['current_responder_index'] = 0
    game_state['round_start_time'] = None
    game_state['click_counts'] = {}
    game_state['disqualified_students'] = set()
    game_state['current_question'] = None
    game_state['question_revealed'] = False
    game_state['question_hint_revealed'] = False
    game_state['question_score'] = 5
    game_state['question_attempts'] = []
    # 不清空 responses，让上一轮数据继续显示直到按钮变绿。
    broadcast_state()

    delay = random.uniform(1.0, 3.0) if mode == 'clicker' else random.uniform(1.0, 5.0)

    active_duration = 10.0 if mode == 'clicker' else 5.0

    def activate():
        eventlet.sleep(delay)
        if game_state['round_state'] != 'waiting':
            return  # 状态已改变，取消本轮激活
        game_state['round_state'] = 'active'
        game_state['round_start_time'] = int(time.time() * 1000)
        game_state['responses'] = []
        game_state['click_counts'] = {}
        broadcast_state()

        def close():
            eventlet.sleep(active_duration)
            if game_state['round_state'] == 'active':
                game_state['round_state'] = 'judging'
                # 连点模式：根据点击次数构建 responses
                if game_state.get('mode') == 'clicker':
                    sorted_clicks = sorted(
                        game_state['click_counts'].items(),
                        key=lambda x: x[1],
                        reverse=True
                    )
                    game_state['responses'] = [
                        {
                            'student_id': sid,
                            'name': STUDENT_MAP.get(sid, '未知'),
                            'nickname': game_state['nicknames'].get(sid, ''),
                            'reaction_time_ms': count,
                            'click_count': count,
                        }
                        for sid, count in sorted_clicks
                    ]
                if len(game_state['responses']) == 0:
                    _end_round_no_winner()
                else:
                    _reveal_current_question()
                    broadcast_state()

        eventlet.spawn(close)

    eventlet.spawn(activate)


@socketio.on('buzz')
def on_buzz(data):
    early_user = get_user(request.sid)
    if early_user:
        early_student_id = early_user['student_id']
        disqualified = game_state.setdefault('disqualified_students', set())
        if game_state['round_state'] == 'waiting' and game_state.get('mode') == 'reaction':
            disqualified.add(early_student_id)
            emit('buzz_disqualified', {'message': '红灯提前点击，本轮取消资格'})
            broadcast_state()
            return
    if game_state['round_state'] != 'active':
        emit('buzz_error', {'message': '现在不是抢答时间'})
        return

    user = get_user(request.sid)
    if not user:
        emit('buzz_error', {'message': '请先登录'})
        return

    student_id = user['student_id']
    if (
        game_state.get('mode') == 'reaction'
        and student_id in game_state.setdefault('disqualified_students', set())
    ):
        emit('buzz_error', {'message': '你已因红灯提前点击被取消本轮资格'})
        return

    # ========== 连点模式 ==========
    if game_state.get('mode') == 'clicker':
        # 累加点击次数
        game_state['click_counts'][student_id] = game_state['click_counts'].get(student_id, 0) + 1
        count = game_state['click_counts'][student_id]
        emit('click_count', {'count': count})
        socketio.emit('click_counts_update', {
            'click_counts': game_state['click_counts'],
        })
        return

    # ========== 抢答模式 ==========
    # 检查是否已经抢答
    for r in game_state['responses']:
        if r['student_id'] == student_id:
            emit('buzz_error', {'message': '你已经抢答过了'})
            return

    # 使用客户端本地计时：从看到绿灯到点击的精确时间。
    now_ms = int(time.time() * 1000)
    server_time = now_ms - game_state['round_start_time']
    client_reaction_ms = int(data.get('client_reaction_ms', server_time))
    client_reaction_ms = max(0, min(client_reaction_ms, 10000))

    game_state['responses'].append({
        'student_id': student_id,
        'name': user['name'],
        'nickname': game_state['nicknames'].get(student_id, ''),
        'reaction_time_ms': client_reaction_ms,
    })

    game_state['responses'].sort(key=lambda r: r['reaction_time_ms'])

    rank = next(i + 1 for i, r in enumerate(game_state['responses']) if r['student_id'] == student_id)
    emit('buzz_success', {
        'reaction_time_ms': client_reaction_ms,
        'rank': rank,
    })

    # 广播最新响应列表。
    socketio.emit('responses_update', {
        'responses': game_state['responses'],
    })


def _finish_correct_answer(responder, submitted_answer=None):
    sid = responder['student_id']
    score = int(game_state.get('question_score', 5) or 5)
    game_state['total_scores'][sid] = game_state['total_scores'].get(sid, 0) + score
    display_name = responder.get('nickname') or responder.get('name') or STUDENT_MAP.get(sid, sid)
    question = game_state.get('current_question') or {}

    game_state['round_history'].append({
        'round_number': game_state['round_number'],
        'responses': list(game_state['responses']),
        'scorer_id': sid,
        'scorer_name': responder.get('name') or STUDENT_MAP.get(sid, sid),
        'scorer_reaction_ms': responder.get('reaction_time_ms'),
        'mode': game_state.get('mode', 'reaction'),
        'score': score,
        'question_number': question.get('number'),
        'submitted_answer': submitted_answer,
    })

    _advance_question()
    game_state['round_state'] = 'idle'
    broadcast_state()
    socketio.emit('answer_correct', {
        'student_id': sid,
        'name': responder.get('name') or STUDENT_MAP.get(sid, sid),
        'nickname': responder.get('nickname', ''),
        'display_name': display_name,
        'score': score,
    })


def _finish_wrong_answer(responder, submitted_answer=None, manual_override=False):
    question = game_state.get('current_question') or {}
    game_state['question_attempts'].append({
        'student_id': responder.get('student_id'),
        'name': responder.get('name'),
        'nickname': responder.get('nickname', ''),
        'answer': submitted_answer,
        'correct': False,
    })

    if manual_override:
        game_state['answer_mode'] = 'choice'
        game_state['question_score'] = 5
        game_state['blank_live_answer'] = ''
    elif game_state.get('answer_mode') == 'blank':
        game_state['answer_mode'] = 'choice'
        game_state['question_score'] = 5
        game_state['blank_live_answer'] = ''
    elif question.get('type') == 'choice' and not game_state.get('question_hint_revealed'):
        game_state['question_hint_revealed'] = True
        game_state['question_score'] = 3

    game_state['current_responder_index'] += 1
    if game_state['current_responder_index'] >= len(game_state['responses']):
        _end_round_no_winner()
    else:
        broadcast_state()


@socketio.on('select_answer_mode')
def on_select_answer_mode(data):
    user = get_user(request.sid)
    responder = _current_responder()
    if not user or not responder:
        emit('answer_result', {'correct': False, 'message': '当前不能选择答题形式'})
        return
    if game_state['round_state'] != 'judging' or not game_state.get('question_revealed'):
        emit('answer_result', {'correct': False, 'message': '当前不能选择答题形式'})
        return
    if responder.get('student_id') != user['student_id']:
        emit('answer_result', {'correct': False, 'message': '只有当前答题人可以选择'})
        return
    if user['student_id'] != game_state.get('first_responder_id'):
        emit('answer_result', {'correct': False, 'message': '只有第一名可以选择题型'})
        return
    if game_state.get('answer_mode'):
        emit('answer_result', {'correct': False, 'message': '题型已经确定'})
        return

    mode = str((data or {}).get('mode', 'choice'))
    if mode not in ('choice', 'blank'):
        mode = 'choice'
    game_state['answer_mode'] = mode
    game_state['question_score'] = 8 if mode == 'blank' else 5
    game_state['blank_live_answer'] = ''
    broadcast_state()


@socketio.on('blank_answer_update')
def on_blank_answer_update(data):
    user = get_user(request.sid)
    responder = _current_responder()
    if not user or not responder:
        return
    if game_state.get('answer_mode') != 'blank':
        return
    if responder.get('student_id') != user['student_id']:
        return
    game_state['blank_live_answer'] = str((data or {}).get('answer', ''))[:200]
    broadcast_state()


@socketio.on('force_submit_blank')
def on_force_submit_blank():
    user = get_user(request.sid)
    if not user or not user['is_admin']:
        emit('error', {'message': '仅管理员可强制提交'})
        return
    responder = _current_responder()
    question = game_state.get('current_question')
    if not responder or not question or game_state.get('answer_mode') != 'blank':
        emit('error', {'message': '当前没有可强制提交的填空题'})
        return
    submitted = game_state.get('blank_live_answer', '').strip()
    if not submitted:
        emit('error', {'message': '当前填空内容为空'})
        return
    expected = question.get('blank_answer') or question.get('answer')
    if _normalize_answer(submitted) == _normalize_answer(expected):
        _finish_correct_answer(responder, submitted)
    else:
        _finish_wrong_answer(responder, submitted)


@socketio.on('submit_answer')
def on_submit_answer(data):
    user = get_user(request.sid)
    if not user:
        emit('error', {'message': '请先登录'})
        return

    if game_state['round_state'] != 'judging' or not game_state.get('question_revealed'):
        emit('answer_result', {'correct': False, 'message': '当前不能答题'})
        return

    responder = _current_responder()
    if not responder or responder.get('student_id') != user['student_id']:
        emit('answer_result', {'correct': False, 'message': '还没有轮到你答题'})
        return

    question = game_state.get('current_question')
    if not question:
        emit('answer_result', {'correct': False, 'message': '当前没有题目'})
        return

    if not game_state.get('answer_mode'):
        emit('answer_result', {'correct': False, 'message': '请先选择答题形式'})
        return

    submitted = str((data or {}).get('answer', '')).strip()
    if not submitted:
        emit('answer_result', {'correct': False, 'message': '请输入答案'})
        return

    if game_state.get('answer_mode') == 'blank':
        expected = question.get('blank_answer') or question.get('answer')
    else:
        expected = question.get('answer')
    is_correct = _normalize_answer(submitted) == _normalize_answer(expected)
    if is_correct:
        emit('answer_result', {'correct': True, 'message': '回答正确'})
        _finish_correct_answer(responder, submitted)
    else:
        emit('answer_result', {'correct': False, 'message': '回答错误，交给下一位'})
        _finish_wrong_answer(responder, submitted)


@socketio.on('judge')
def on_judge(data):
    """Admin judges the current answer."""
    user = get_user(request.sid)
    if not user or not user['is_admin']:
        emit('error', {'message': '仅管理员可评判'})
        return

    if game_state['round_state'] != 'judging':
        emit('error', {'message': '当前不在评判阶段'})
        return

    is_correct = data.get('correct', False)
    idx = game_state['current_responder_index']

    if idx >= len(game_state['responses']):
        _end_round_no_winner()
        return

    responder = game_state['responses'][idx]
    if is_correct:
        _finish_correct_answer(responder, None)
    else:
        _finish_wrong_answer(responder, None, manual_override=True)

def _end_round_no_winner():
    """End the round with no winner."""
    game_state['round_history'].append({
        'round_number': game_state['round_number'],
        'responses': list(game_state['responses']),
        'scorer_id': None,
        'scorer_name': None,
        'scorer_reaction_ms': None,
        'mode': game_state.get('mode', 'reaction'),
    })
    game_state['round_state'] = 'idle'
    broadcast_state()


@socketio.on('clear_all')
def on_clear_all():
    user = get_user(request.sid)
    if not user or not user['is_admin']:
        emit('error', {'message': '仅管理员可清空数据'})
        return

    game_state['total_scores'] = {}
    game_state['round_history'] = []
    game_state['responses'] = []
    game_state['nicknames'] = {}
    game_state['click_counts'] = {}
    game_state['disqualified_students'] = set()
    game_state['account_passwords'] = {}
    game_state['current_responder_index'] = 0
    game_state['round_state'] = 'idle'
    game_state['round_number'] = 0
    game_state['mode'] = 'reaction'
    game_state['question_bank'] = []
    game_state['question_bank_name'] = ''
    game_state['current_question_index'] = 0
    game_state['current_question'] = None
    game_state['question_revealed'] = False
    game_state['question_hint_revealed'] = False
    game_state['question_score'] = 5
    game_state['question_attempts'] = []
    game_state['answer_mode'] = None
    game_state['first_responder_id'] = None
    game_state['blank_live_answer'] = ''
    broadcast_state()


@socketio.on('cancel_round')
def on_cancel_round():
    """Admin cancels the current round."""
    user = get_user(request.sid)
    if not user or not user['is_admin']:
        return

    if game_state['round_state'] in ('waiting', 'active', 'judging'):
        game_state['round_state'] = 'idle'
        game_state['responses'] = []
        game_state['current_responder_index'] = 0
        game_state['round_start_time'] = None
        game_state['click_counts'] = {}
        game_state['disqualified_students'] = set()
        game_state['current_question'] = None
        game_state['question_revealed'] = False
        game_state['question_hint_revealed'] = False
        game_state['question_score'] = 5
        game_state['question_attempts'] = []
        game_state['answer_mode'] = None
        game_state['first_responder_id'] = None
        game_state['blank_live_answer'] = ''
        broadcast_state()


# ========== 启动 ==========
if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))

    # 获取本机局域网 IP
    def get_local_ip():
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(('8.8.8.8', 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return '127.0.0.1'

    local_ip = get_local_ip()
    print('')
    print('=' * 54)
    print('  课堂抢答系统 已启动')
    print('')
    print(f'  管理员账号: {ADMIN_ID}')
    print('')
    print(f'  本机访问:      http://127.0.0.1:{port}')
    print(f'  局域网访问:    http://{local_ip}:{port}')
    print('')
    print('  请将局域网地址发送给同学')
    print('=' * 54)
    print('')
    socketio.run(app, host='0.0.0.0', port=port, debug=False)
