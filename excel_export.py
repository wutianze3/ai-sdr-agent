"""Excel presentation of the same filtered records used by JSON and CSV."""
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


# Chinese header, definition, column width
COLUMNS = {
    'id': ('线索编号','数据库中的线索标识',14),
    'mode': ('分析模式','example 为构造示例，model 为模型分析',14),
    'review_status': ('审核状态','pending 未经人工确认，reviewed 已审核',16),
    'company_verification_status': ('企业核实状态','unverified 未核实，verified 已核实',18),
    'verified_legal_name': ('已核实法定名称','经人工核实的主体名称',32),
    'verification_source': ('核实来源','人工核实时填写的依据',44),
    'audio_sha256': ('录音标识','原录音内容的 SHA-256 摘要',36),
    'transcript_revision': ('转写版本','该线索关联的转写修订号',14),
    'security_code': ('证券代码','当前抬头与已解析主体一致时，从对应候选取得的唯一代码',14),
    'company_name': ('企业抬头','当前保存的企业名称或原称呼',32),
    'industry': ('行业','客户所处行业',18),
    'area': ('地区','客户所述地区',18),
    'contact_name': ('联系人','客户提供的联系人称呼',16),
    'contact_title': ('联系人职位','有证据支持的职位',18),
    'phone': ('手机号','原始电话号码文本，保留前导零',22),
    'intent_level': ('意向等级','high、medium 或 low',14),
    'intent_reason': ('意向判断理由','当前版本的评分或人工订正理由',62),
    'demand_summary': ('客户需求','有客户原话支持的需求',44),
    'mendian': ('门店数','保留原文数量及范围',14),
    'shejishi': ('设计师人数','有明确计数对象的设计师数量',16),
    'call_time': ('通话时间','转写中明确提及的本次通话时间',22),
    'next_action': ('下一步行动','已约定的后续安排',40),
    'confidence_score': ('信息完整度','0 至 1 的完整度指标',16),
    'need_human_review': ('仍需人工处理','当前 SQL 是否仍需人工处理',18),
}


def workbook_bytes(records, fields):
    book = Workbook()
    sheet = book.active
    sheet.title = '销售线索'
    notes = book.create_sheet('字段说明')
    sheet.append([COLUMNS[k][0] for k in fields])
    notes.append(['中文表头','原始字段名','说明'])
    for key in fields:
        title, description, _ = COLUMNS[key]
        notes.append([title,key,description])
    for row_index,record in enumerate(records,2):
        values = [record.get(k) for k in fields]
        if any(isinstance(v,str) and len(v)>32767 for v in values):
            raise ValueError('字段超过 Excel 单元格的 32767 字符上限，请下载 JSON 或 CSV。')
        sheet.append(values)
        for column,key in enumerate(fields,1):
            cell=sheet.cell(row_index,column)
            if key=='id' and cell.value is not None:
                cell.value=str(cell.value)
            if isinstance(cell.value,str):
                cell.data_type = 's'
                cell.number_format = '@'
            cell.alignment = Alignment(vertical='top',wrap_text=True)
    for table,widths in [(sheet,[COLUMNS[k][2] for k in fields]),(notes,[22,32,70])]:
        table.freeze_panes = 'A2'
        table.auto_filter.ref = table.dimensions
        for i,width in enumerate(widths,1):
            table.column_dimensions[get_column_letter(i)].width = width
        for cell in table[1]:
            cell.font = Font(bold=True,color='FFFFFF')
            cell.fill = PatternFill('solid',fgColor='285575')
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()
