import streamlit as st
from agent import config_signature, probe_model, model_config


def connection_panel():
    signature = config_signature()
    if not all(model_config()):
        st.info('真实模型尚未配置完整。请在本机 .env 填写 API_KEY、BASE_URL、MODEL，重启后测试连接。')
    if st.button('测试模型连接',help='仅发送固定 JSON 测试消息，不包含客户信息。'):
        st.session_state.pop('tested_model',None)
        try:
            probe_model()
        except Exception as exc:
            hints = {401:'检查 API_KEY。',403:'检查账号和模型调用权限。',404:'核对 BASE_URL 和模型 ID。',
                     400:'检查模型是否支持 temperature=0 和 JSON 对象输出。',429:'检查配额或稍后重试。'}
            status = getattr(exc,'status_code',None)
            message = str(exc) if type(exc) is ValueError else (
                f'{type(exc).__name__}。'+hints.get(status,'请检查网络、服务地址或 JSON 响应格式。'))
            st.error('连接测试失败：'+message)
        else:
            st.session_state['tested_model'] = signature
    ready = st.session_state.get('tested_model') == signature
    if ready:
        st.success('当前模型已通过 JSON 连接测试。')
    else:
        st.caption('请先测试模型连接，通过后可提交转写。')
    return ready
