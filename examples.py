EXAMPLES = [
 {'name':'高意向 · 企业简称','transcript':'销售：我们支持快速出图。\n客户：我们在杭州做全屋定制，叫木里木外。\n客户：设计部有15个人，现在出图慢，和工厂对接常出错。\n客户：下个月想试用，一年几万块预算可以接受。\n客户：你加我微信发方案，手机号是13800001234。',
  'data':{'fields':{'company_name':'木里木外','industry':'全屋定制','area':'杭州','phone':'13800001234','demand_summary':'出图慢，和工厂对接常出错','next_action':'加我微信发方案'},'evidence':{'company_name':{'quote':'叫木里木外','speaker':'customer'},'industry':{'quote':'做全屋定制','speaker':'customer'},'area':{'quote':'在杭州','speaker':'customer'},'phone':{'quote':'手机号是13800001234','speaker':'customer'},'demand_summary':{'quote':'出图慢，和工厂对接常出错','speaker':'customer'},'next_action':{'quote':'你加我微信发方案','speaker':'customer'}},'quantities':{'department':{'value':'15','quote':'设计部有15个人'}},'company_raw':'木里木外','signals':{'pain':{'quote':'出图慢，和工厂对接常出错','speaker':'customer'},'budget':{'quote':'一年几万块预算可以接受','speaker':'customer'},'timeline':{'quote':'下个月想试用','speaker':'customer'},'scale':{'quote':'设计部有15个人','speaker':'customer'},'next_step':{'quote':'你加我微信发方案','speaker':'customer'}}}},
 {'name':'中意向 · 转写错误与缺失','transcript':'销售：我们产品能一键出图。\n客户：我们在苏州，名字转写可能是木里木歪，做定制家具。\n客户：目前画图有点慢，先发资料看看。',
  'data':{'fields':{'company_name':'木里木歪','industry':'定制家具','area':'苏州','demand_summary':'画图有点慢','next_action':'先发资料看看'},'evidence':{'company_name':{'quote':'木里木歪','speaker':'customer'},'industry':{'quote':'做定制家具','speaker':'customer'},'area':{'quote':'在苏州','speaker':'customer'},'demand_summary':{'quote':'画图有点慢','speaker':'customer'},'next_action':{'quote':'先发资料看看','speaker':'customer'}},'company_raw':'木里木歪','signals':{'pain':{'quote':'画图有点慢','speaker':'customer'},'next_step':{'quote':'先发资料看看','speaker':'customer'}}}},
 {'name':'低意向 · 客户明确否定','transcript':'销售：我们的软件可以降低成本，您考虑采购吗？\n客户：我们叫星河，在上海。\n客户：今年没有预算，也不考虑采购，请不要再联系。',
  'data':{'fields':{'company_name':'星河','area':'上海'},'evidence':{'company_name':{'quote':'叫星河','speaker':'customer'},'area':{'quote':'在上海','speaker':'customer'}},'company_raw':'星河','rejection':{'quote':'今年没有预算，也不考虑采购，请不要再联系','speaker':'customer'}}},
 {'name':'企业歧义 · 同名简称','transcript':'销售：请问贵司全称是什么？\n客户：我们在南京，大家都叫华新，具体营业执照名称我现在不清楚。\n客户：门店有3家，后面再联系。',
  'data':{'fields':{'company_name':'华新','area':'南京','mendian':'3','next_action':'后面再联系'},'evidence':{'company_name':{'quote':'叫华新','speaker':'customer'},'area':{'quote':'在南京','speaker':'customer'},'mendian':{'quote':'门店有3家','speaker':'customer'},'next_action':{'quote':'后面再联系','speaker':'customer'}},'company_raw':'华新','signals':{'scale':{'quote':'门店有3家','speaker':'customer'}}}},
 {'name':'更换意愿与主动询价 · 人工构造','transcript':'销售：你们考虑调整工具吗？\n客户：我想换软件。一年多少钱？\n客户：报价发给我，这周我看一下。',
  'data':{'fields':{'demand_summary':'我想换软件','next_action':'报价发给我'},
          'evidence':{'demand_summary':{'quote':'我想换软件','speaker':'customer'},'next_action':{'quote':'报价发给我','speaker':'customer'}},
          'signals':{'replacement':{'quote':'我想换软件','speaker':'customer'},
                     'price_inquiry':{'quote':'一年多少钱','speaker':'customer'},'next_step':{'quote':'报价发给我','speaker':'customer'}}}},
]

# Public issuer identity, synthetic dialogue. Full name comes from the lookup.
EXAMPLES.append({'name':'公开企业还原 · 人工构造对话','transcript':'客户：我们就是尚品宅配，证券代码是300616。\n客户：我们在广州做家具，需要打通拆单。\n客户：下周安排试用。',
    'data':{'company_raw':'尚品宅配','fields':{'area':'广州','industry':'家具','demand_summary':'需要打通拆单','next_action':'下周安排试用'},
            'evidence':{k:{'quote':v,'speaker':'customer'} for k,v in
                        [('area','在广州'),('industry','做家具'),('demand_summary','需要打通拆单'),('next_action','下周安排试用')]},
            'signals':{'demand':{'quote':'需要打通拆单','speaker':'customer'}}}})

# Neither the full name nor a stock code is included in these inputs.
for label,spoken in [('简称还原','兔宝宝'),('同音错字','兔宝保')]:
    EXAMPLES.append(dict(name=label+' · 无证券代码（人工构造）',
        transcript=f'客户：我们公司简称是{spoken}。\n客户：在德清，属于制造业。',
        data={'fields':{'area':'德清','industry':'制造业'},
              'evidence':{k:{'quote':'在德清，属于制造业。','speaker':'customer'} for k in ('area','industry')}}))

# Matched synthetic calls keep motivation and price inquiry constant.
for label, proposal, reply in (
    ('被动同意添加','我可以加您微信吗？','可以，您加我微信吧'),
    ('主动索要联系方式','还有什么想了解的？','把你的联系方式发给我'),
    ('约定演示','安排周三下午三点演示，可以吗？','就定周三下午三点演示'),
):
    EXAMPLES.append({'name':f'跟进对照 · {label}（人工构造）',
        'transcript':f'客户：我想换软件。\n客户：一年多少钱？\n销售：{proposal}\n客户：{reply}。',
        'data':{'fields':{'demand_summary':'我想换软件','next_action':reply},
                'evidence':{'demand_summary':{'quote':'我想换软件','speaker':'customer'},
                            'next_action':{'quote':reply,'speaker':'customer'}},'signals':{
            'replacement':{'quote':'我想换软件','speaker':'customer'},
            'price_inquiry':{'quote':'一年多少钱','speaker':'customer'}}}})
