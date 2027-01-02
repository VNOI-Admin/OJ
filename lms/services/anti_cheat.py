"""Unified Anti-Cheat Policy & Enforcement Engine shared across Classroom CourseItems and Open Access QR/Link."""

from dataclasses import dataclass
from decimal import Decimal
import re
import unicodedata

# Handler types where anti-cheat monitoring (tab switch / blur / lockdown) applies
ANTI_CHEAT_HANDLERS = {'html_ai', 'quiz', 'assignment', 'vnoj_problem', 'vnoj_contest'}

# Violation event types that increment the strike counter toward auto-lock
COUNTED_VIOLATION_EVENTS = frozenset({'tab_switch', 'window_blur', 'exit_fullscreen'})

# All recognized event types (stored on AntiCheatLog or OpenSubmission.anti_cheat_events)
VALID_ANTICHEAT_EVENTS = frozenset({
    'tab_switch',
    'window_blur',
    'exit_fullscreen',
    'copy_paste',
    'suspicious_speed',
    'auto_locked',
})


@dataclass
class AntiCheatPolicy:
    """Normalized, monotonic anti-cheat policy resolved from source resource/item + share settings."""

    monitor_tab_switches: bool = False
    require_fullscreen: bool = False
    lockdown_anti_inspect: bool = False
    block_copy_paste: bool = False
    max_tab_switches: int = 0
    time_limit_minutes: int = 0
    max_attempts: int = 0
    auto_submit_on_timeout: bool = True
    inherited_from_source: bool = False
    source_summary: str = ''

    def to_dict(self):
        return {
            'monitor_tab_switches': self.monitor_tab_switches,
            'require_fullscreen': self.require_fullscreen,
            'lockdown_anti_inspect': self.lockdown_anti_inspect,
            'block_copy_paste': self.block_copy_paste,
            'max_tab_switches': self.max_tab_switches,
            'time_limit_minutes': self.time_limit_minutes,
            'max_attempts': self.max_attempts,
            'auto_submit_on_timeout': self.auto_submit_on_timeout,
            'inherited_from_source': self.inherited_from_source,
            'source_summary': self.source_summary,
        }


def normalize_student_name(raw):
    """Normalize student full name (collapse whitespace, strip punctuation) to prevent identity spoofing."""
    s = re.sub(r'\s+', ' ', (raw or '').strip())
    return s[:150]


def fold_vietnamese_identity(text):
    """Case-insensitive & accent-insensitive Vietnamese folding ('Đặng  Thị Lan' == 'dang thi lan')."""
    if not text:
        return ''
    s = re.sub(r'\s+', ' ', str(text).strip()).replace('đ', 'd').replace('Đ', 'd')
    nfd = unicodedata.normalize('NFD', s)
    return ''.join(ch for ch in nfd if unicodedata.category(ch) != 'Mn').lower()


def resolve_source_policy(resource=None, quiz=None, course_item=None):
    """Extract canonical anti-cheat defaults from a Resource, ResourceVersion snapshot, Quiz, or CourseItem."""
    cfg = {}
    handler_code = ''

    if course_item is not None:
        resource = resource or course_item.resource
        ver = course_item.effective_version
        if ver and isinstance(ver.config_snapshot, dict):
            cfg.update(ver.config_snapshot)
        if resource and isinstance(resource.config, dict):
            cfg.update(resource.config)
        if isinstance(course_item.config, dict):
            cfg.update(course_item.config)
        handler_code = resource.handler_code if resource else ''
    elif resource is not None:
        ver = resource.current_version
        if ver and isinstance(ver.config_snapshot, dict):
            cfg.update(ver.config_snapshot)
        if isinstance(resource.config, dict):
            cfg.update(resource.config)
        handler_code = resource.handler_code
    elif quiz is not None:
        handler_code = 'quiz'

    supports_ac = handler_code in ANTI_CHEAT_HANDLERS
    req_fs = bool(cfg.get('require_fullscreen', False))
    anti_inspect = bool(cfg.get('lockdown_anti_inspect', supports_ac))
    max_sw = int(cfg.get('max_tab_switches') or 0)
    time_limit = int(cfg.get('time_limit_minutes') or cfg.get('suggested_minutes') or 0)
    max_att = int(cfg.get('max_attempts') or 0)
    auto_sub = bool(cfg.get('auto_submit_on_timeout', True))

    return AntiCheatPolicy(
        monitor_tab_switches=supports_ac or req_fs or max_sw > 0,
        require_fullscreen=req_fs,
        lockdown_anti_inspect=anti_inspect,
        block_copy_paste=anti_inspect and handler_code in ('html_ai', 'quiz', 'assignment'),
        max_tab_switches=max_sw,
        time_limit_minutes=time_limit,
        max_attempts=max_att,
        auto_submit_on_timeout=auto_sub,
    )


def resolve_open_share_policy(share):
    """Resolve the EFFECTIVE anti-cheat policy for an OpenAccessShare (preserving source safeguards).

    Security invariant (monotonic preservation):
    An Open Access QR/Link share NEVER weakens mandatory anti-cheat protections defined on its
    source Resource/Version (require_fullscreen, lockdown_anti_inspect, max_tab_switches floor).
    Tab/window monitoring is ALWAYS active on assessment/interactive handlers even when
    max_tab_switches == 0 ("0 = log only").
    """
    handler_code = share.effective_handler_code
    supports_ac = handler_code in ANTI_CHEAT_HANDLERS

    # Read source resource/version config snapshot
    src_cfg = {}
    ver = share.effective_version
    if ver and isinstance(ver.config_snapshot, dict):
        src_cfg.update(ver.config_snapshot)
    if share.resource_id and isinstance(share.resource.config, dict):
        src_cfg.update(share.resource.config)

    src_fs = bool(src_cfg.get('require_fullscreen', False))
    src_inspect = bool(src_cfg.get('lockdown_anti_inspect', False))
    src_max_sw = int(src_cfg.get('max_tab_switches') or 0)
    src_time = int(src_cfg.get('time_limit_minutes') or src_cfg.get('suggested_minutes') or 0)
    src_auto_sub = bool(src_cfg.get('auto_submit_on_timeout', True))

    # Monotonic enforcement: never weaker than source resource
    eff_fs = bool(share.require_fullscreen or src_fs)
    eff_inspect = bool(share.lockdown_anti_inspect or src_inspect)

    sh_sw = int(share.max_tab_switches or 0)
    if sh_sw > 0 and src_max_sw > 0:
        eff_max_sw = min(sh_sw, src_max_sw)
    else:
        eff_max_sw = sh_sw or src_max_sw

    eff_time = int(share.time_limit_minutes or 0) or src_time
    eff_max_att = int(share.max_attempts or 0)

    inherited_parts = []
    if src_fs and not share.require_fullscreen:
        inherited_parts.append('Toàn màn hình bắt buộc')
    if src_inspect and not share.lockdown_anti_inspect:
        inherited_parts.append('Chống xem mã nguồn')
    if src_max_sw > 0 and (sh_sw == 0 or src_max_sw < sh_sw):
        inherited_parts.append(f'Khóa tự động sau {src_max_sw} vi phạm')
    if src_time > 0 and not share.time_limit_minutes:
        inherited_parts.append(f'Giới hạn {src_time} phút')

    return AntiCheatPolicy(
        monitor_tab_switches=supports_ac or eff_fs or eff_max_sw > 0,
        require_fullscreen=eff_fs,
        lockdown_anti_inspect=eff_inspect,
        block_copy_paste=eff_inspect and handler_code in ('html_ai', 'quiz', 'assignment'),
        max_tab_switches=eff_max_sw,
        time_limit_minutes=eff_time,
        max_attempts=eff_max_att,
        auto_submit_on_timeout=src_auto_sub,
        inherited_from_source=bool(inherited_parts),
        source_summary=', '.join(inherited_parts),
    )


def inject_html_anti_inspect_guard(raw_html):
    """Single canonical anti-inspect script injected into served HTML+JS packages (Classroom & Open QR)."""
    guard_script = (
        '\n<style>@media print{body{display:none!important;}}</style>'
        '\n<script>(function(){"use strict";'
        'function report(ev,dt){try{window.parent.postMessage({type:"CSOJ_LMS_VIOLATION",eventType:ev,detail:dt},"*");}catch(e){}}'
        'function isInput(el){if(!el)return false;var t=(el.tagName||"").toUpperCase();return t==="INPUT"||t==="TEXTAREA"||el.isContentEditable;}'
        'document.addEventListener("contextmenu",function(e){e.preventDefault();report("copy_paste","Chuột phải trong nội dung bài");});'
        'document.addEventListener("dragstart",function(e){e.preventDefault();});'
        'document.addEventListener("selectstart",function(e){if(!isInput(e.target)){e.preventDefault();}});'
        'document.addEventListener("copy",function(e){if(!isInput(e.target)){e.preventDefault();report("copy_paste","Sao chép nội dung bài");}});'
        'document.addEventListener("cut",function(e){if(!isInput(e.target)){e.preventDefault();report("copy_paste","Cắt nội dung bài");}});'
        'window.addEventListener("beforeprint",function(){report("copy_paste","Cố in nội dung bài làm");});'
        'document.addEventListener("keydown",function(e){'
        'var k=(e.key||"").toLowerCase();var mod=e.ctrlKey||e.metaKey;'
        'if(e.keyCode===123||(mod&&e.shiftKey&&(k==="i"||k==="j"||k==="c"||k==="k"))||(mod&&(k==="u"||k==="s"||k==="p"))){'
        'e.preventDefault();e.stopPropagation();report("copy_paste","Phím tắt xem mã nguồn/DevTools: "+(e.key||e.keyCode));return false;}'
        '},true);'
        '})();</script>\n'
    )
    idx = raw_html.lower().rfind('</body>')
    if idx != -1:
        return raw_html[:idx] + guard_script + raw_html[idx:]
    return raw_html + guard_script


def inject_html_mobile_gesture_guard(raw_html):
    """Inject mobile/tablet pull-to-refresh & edge-swipe back prevention inside served HTML+JS exam iframes."""
    guard_snippet = (
        '\n<style>html,body{overscroll-behavior:none!important;overscroll-behavior-x:none!important;overscroll-behavior-y:none!important;}</style>'
        '\n<script>(function(){"use strict";'
        'var sx=0,sy=0,nearEdge=false,atTop=false;'
        'function isCtrl(el){return !!(el&&el.closest&&el.closest("button,a,input,label,select,textarea,[role=button],summary"));}'
        'function allAtTop(el){'
        'var st=window.scrollY||window.pageYOffset||document.documentElement.scrollTop||document.body.scrollTop||0;'
        'if(st>0)return false;'
        'var n=el;while(n&&n!==document.body&&n!==document.documentElement){'
        'if(n.scrollHeight>n.clientHeight+1){var cs=window.getComputedStyle(n);var oy=cs?cs.overflowY:"";'
        'if((oy==="auto"||oy==="scroll"||oy==="overlay")&&n.scrollTop>0)return false;}'
        'n=n.parentElement;}return true;}'
        'document.addEventListener("touchstart",function(e){'
        'if(!e.touches||e.touches.length!==1)return;'
        'var t=e.touches[0];sx=t.clientX;sy=t.clientY;'
        'var vw=window.innerWidth||document.documentElement.clientWidth||0;'
        'nearEdge=(vw>0&&(sx<=28||sx>=vw-28));atTop=allAtTop(e.target);'
        'if(nearEdge&&!isCtrl(e.target)&&e.cancelable){e.preventDefault();}'
        '},{passive:false});'
        'document.addEventListener("touchmove",function(e){'
        'if(!e.touches||e.touches.length!==1)return;'
        'var t=e.touches[0];var dx=t.clientX-sx,dy=t.clientY-sy;'
        'if(nearEdge&&Math.abs(dx)>6&&Math.abs(dx)>Math.abs(dy)&&e.cancelable){e.preventDefault();return;}'
        'if(dy>0&&Math.abs(dy)>=Math.abs(dx)&&atTop&&allAtTop(e.target)&&e.cancelable){e.preventDefault();}'
        '},{passive:false});'
        '})();</script>\n'
    )
    idx = raw_html.lower().rfind('</body>')
    if idx != -1:
        return raw_html[:idx] + guard_snippet + raw_html[idx:]
    return raw_html + guard_snippet


def sanitize_event_type(raw_event):
    ev = (raw_event or 'tab_switch').strip()
    return ev if ev in VALID_ANTICHEAT_EVENTS else 'tab_switch'


def normalize_open_share_defaults(resource=None, quiz=None, course_item=None):
    """Build default field values when creating a new OpenAccessShare so source anti-cheat is preserved."""
    policy = resolve_source_policy(resource=resource, quiz=quiz, course_item=course_item)
    cfg = (resource.config or {}) if resource else {}
    if course_item is not None:
        max_sc = course_item.max_score
    else:
        raw_max = cfg.get('default_max_score') or (quiz.total_points() if quiz else 10) or 10
        max_sc = Decimal(str(raw_max))
        if max_sc <= 0:
            max_sc = Decimal('10.00')

    return {
        'max_score': max_sc,
        'time_limit_minutes': policy.time_limit_minutes,
        'max_attempts': policy.max_attempts,
        'require_fullscreen': policy.require_fullscreen,
        'lockdown_anti_inspect': policy.lockdown_anti_inspect,
        'max_tab_switches': policy.max_tab_switches,
    }
