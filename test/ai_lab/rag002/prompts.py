"""Assemble lab profiles from the pinned checkout without importing robot services."""
import ast
from pathlib import Path

ROOT=Path(__file__).resolve().parents[3]


def constant(filename,key):
    for node in ast.parse((ROOT/filename).read_text(encoding='utf8')).body:
        if isinstance(node,ast.Assign) and any(getattr(t,'id',None)==key for t in node.targets):
            v=node.value
            if isinstance(v,ast.Call) and isinstance(v.func,ast.Attribute) and v.func.attr=='strip':
                return ast.literal_eval(v.func.value).strip()
    raise ValueError(key)


def profiles(lib):
    original=(ROOT/'voice/config/prompt.txt').read_text(encoding='utf8').strip()
    camera=constant('voice/hb_voice/vision_tools.py','VISION_TOOL_INSTRUCTIONS')
    tasks=constant('assistant/runtime/r1_assistant/voice.py','INSTRUCTIONS')
    gestures=constant('voice/hb_voice/gesture_tools.py','GESTURE_TOOL_INSTRUCTIONS')
    pinned='\n\n'.join((camera,tasks))
    return {'base':original+'\n\n'+pinned,
            'rag':lib.core+'\n\n'+pinned,
            'chat':lib.core+'\nBạn chỉ trò chuyện bằng lời. Không có quyền dùng công cụ.',
            'gesture':lib.core+'\n\n'+pinned+'\n\n'+gestures}


def messages(system,question,context):
    # Never promote a transcript or result to system role.
    suffix=('\nDữ kiện tham khảo của lượt này: '+context) if context else ''
    return [{'role':'system','content':system},
            {'role':'user','content':question+suffix}]
