"""Carry the actual Telegram message/agent turn identity to mutating MCP calls."""
import contextvars
import hashlib
import json

message_identity = contextvars.ContextVar('budugu_message_identity', default='')
message_text = contextvars.ContextVar('budugu_message_text', default='')
MUTATIONS = {'deniki_log_expense','study_card','study_plan','apply_action','log_meal','move_entry','meal_skip','undo_change','resolve_projection','save_record','change_record_status','delete_record',
             'learn_preference','forget_learning','validate_workflow','execute_workflow','record_failure','observe_workflow'}


def operation_identity(turn, tool, args):
    if not turn:
        return ''
    clean = {key:value for key,value in args.items() if key!='operation_id'}
    payload = json.dumps([turn,tool,clean],sort_keys=True,separators=(',',':'),ensure_ascii=False)
    return 'hermes:'+hashlib.sha256(payload.encode()).hexdigest()


def install():
    from gateway.run import GatewayRunner
    from tools import mcp_tool
    original_message = GatewayRunner._handle_message
    original_handler = mcp_tool._make_tool_handler

    async def handle_message(self,event,*args,**kwargs):
        update = getattr(event,'platform_update_id',None)
        message = getattr(event,'message_id',None)
        source = getattr(event,'source',None)
        chat = getattr(source,'chat_id',None)
        identity = f'telegram:{chat}:{update if update is not None else message}' if chat and (update is not None or message is not None) else ''
        token = message_identity.set(identity)
        text = getattr(event,'text','') if not getattr(event,'internal',False) else ''
        text_token = message_text.set(text[:4000] if isinstance(text,str) else '')
        try:
            return await original_message(self,event,*args,**kwargs)
        finally:
            message_text.reset(text_token)
            message_identity.reset(token)

    def make_handler(server_name,tool_name,tool_timeout):
        handler = original_handler(server_name,tool_name,tool_timeout)
        if server_name!='budugu' or tool_name not in MUTATIONS:
            return handler

        def with_identity(args,**kwargs):
            if tool_name=='deniki_log_expense':
                args = {**args,'owner_text':message_text.get()}
            turn = message_identity.get()
            if not turn:
                # Hermes sets these correlation context variables while
                # dispatching tool calls, including from parallel workers.
                try:
                    from tools.approval import _approval_turn_id, _approval_session_key
                    current = _approval_turn_id.get()
                    turn = f'{_approval_session_key.get()}:{current}' if current else ''
                except ImportError:
                    pass
            key = operation_identity(turn,tool_name,args)
            if key:
                args = {**args,'operation_id':key}
                if tool_name in ('learn_preference','observe_workflow'):
                    args['evidence_id']=hashlib.sha256(turn.encode()).hexdigest()
            return handler(args,**kwargs)
        return with_identity

    GatewayRunner._handle_message = handle_message
    mcp_tool._make_tool_handler = make_handler
