"""Literal-only HPM commands accepted by the native V4 command console."""
import re

from mklink.capture_clock import firmware_lines
from mklink.probe_info import pika_free


OPERATIONS = frozenset("""
    board flash_cfg program program_hex program_verified jtag_presence_supported
    read_idcode debug_version debug otp_user otp_user_lock isp_supported
    isp_otp_supported isp_otp_read isp_otp_user isp_otp_user_supported isp_config
    isp_program isp_link_probe isp_otp_profile_supported isp_otp_profile_read
    isp_otp_profile_word isp_otp_job_supported isp_otp_job_config isp_otp_job_add
    isp_otp_job_clear
""".split())
JOB_OPERATIONS = frozenset("""
    board flash_cfg program program_hex program_verified isp_config isp_program
    isp_otp_job_clear isp_otp_job_config isp_otp_job_add
""".split())
_INTEGER = r'-?(?:0[xX][0-9a-fA-F]+|[0-9]+)'
_STRING = r"""(?:"[^"\\\x00-\x1f\x7f]*"|'[^'\\\x00-\x1f\x7f]*')"""
_LITERAL = rf'(?:{_INTEGER}|{_STRING})'
_CALL = re.compile(rf'hpm\.([a-z_]+)\([ \t]*(?:{_LITERAL}(?:[ \t]*,[ \t]*{_LITERAL})*)?[ \t]*\)')
_MARKERS = {
    'MKLINK_HPM_ISP_API': 'isp_supported',
    'MKLINK_HPM_ISP_OTP_API': 'isp_otp_supported',
    'MKLINK_HPM_ISP_OTP_USER_API': 'isp_otp_user_supported',
    'MKLINK_HPM_ISP_OTP_PROFILE_API': 'isp_otp_profile_supported',
    'MKLINK_HPM_ISP_OTP_JOB_API': 'isp_otp_job_supported',
    'MKLINK_HOST_RESULT': ('isp_link_probe', 'jtag_presence_supported', 'read_idcode'),
}


def enabled(bridge):
    return pika_free(bridge) and any(re.fullmatch(r'V4\.\d+\.\d+', line) for line in firmware_lines(bridge))


def operation(line, *, offline=False):
    if not isinstance(line, str) or len(line.encode('utf-8')) > 2047:
        return None
    match = _CALL.fullmatch(line)
    allowed = JOB_OPERATIONS if offline else OPERATIONS
    return match[1] if match and match[1] in allowed else None


def valid_job_clock(hz):
    return type(hz) is int and (1000 <= hz <= 10000000 or hz in (20000000, 30000000))


def recipe(calls, *, automatic=False, max_success_count=None, jtag_clock_hz=None):
    if not calls or any(not operation(line, offline=True) for line in calls):
        raise ValueError('Invalid or oversized HPMJOB1 command')
    names = [operation(line, offline=True) for line in calls]
    isp = any(name.startswith('isp_') for name in names)
    if jtag_clock_hz is not None and (isp or not valid_job_clock(jtag_clock_hz)):
        raise ValueError('Invalid offline JTAG clock or protocol')
    if automatic and isp and max_success_count is None:
        raise ValueError('UART ISP does not detect physical board exchange')
    header = 'HPMJOB2 AUTO' if automatic else 'HPMJOB1'
    if max_success_count is not None:
        if type(max_success_count) is not int or not 0 <= max_success_count <= 999999:
            raise ValueError('HPM success limit must be an integer from 0 to 999999')
        operations = set(names)
        programs = {'program', 'program_hex', 'program_verified'}
        if isp:
            if names != ['isp_config', 'isp_program'] or not re.match(r'hpm\.isp_program\("[a-f0-9]{32}",\s*1\s*,', calls[1]):
                raise ValueError('Tracked UART ISP requires one non-OTP programming cycle')
        elif operations - programs - {'board', 'flash_cfg'} or not operations & programs:
            raise ValueError('Tracked HPM jobs require JTAG programming operations')
        header = ('HPMJOB4 ISP ' if isp else 'HPMJOB3 COUNT ') + str(max_success_count) + (' AUTO' if automatic else '')
    if jtag_clock_hz is not None:
        calls = [f'hpm.jtag_clock({jtag_clock_hz})', *calls]
    text = '\n'.join((header, *calls, ''))
    if len(text.encode('utf-8')) > 16384:
        raise ValueError('HPMJOB1 exceeds the firmware limit of 16 KiB')
    return text


def prepare(line):
    """Strip the old host-side result label. Only a fixed call reaches USB."""
    if operation(line):
        return line, None
    if line.startswith('print(') and line.endswith(')'):
        inner = line[6:-1]
        if operation(inner):
            return inner, None
        marked = re.fullmatch(r'"(MKLINK_[A-Z_]+)",[ \t]*(hpm\..*)', inner)
        if marked:
            marker, call = marked.groups()
            allowed = _MARKERS.get(marker)
            name = operation(call)
            if name and (name == allowed or isinstance(allowed, tuple) and name in allowed):
                return call, marker
    return line, None


def label_result(response, marker):
    """Preserve diagnostic records. Only the actual signed return value gets a label."""
    if marker is None:
        return response
    matches = list(re.finditer(r'(?m)^[ \t]*(-?[0-9]+)[ \t]*\r?$', response))
    if len(matches) != 1:
        raise ValueError('Missing or ambiguous native HPM return code; outcome unknown, do not replay')
    match = matches[0]
    return response[:match.start(1)] + marker + ' ' + response[match.start(1):]
