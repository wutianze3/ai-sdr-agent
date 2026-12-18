"""Optional public-name lookup. Registry candidates require human verification."""
import requests
import json
from pathlib import Path
from enterprise import SCOPE,context,name_match

DOMESTIC_SCOPE = SCOPE


def domestic_candidates(*names, area='',industry=''):
    names={n.strip() for n in names if n and n.strip()}
    rows=json.loads(Path(__file__).with_name('domestic_sources.json').read_text(encoding='utf8'))
    results=[]
    for row in rows:
        rank,basis,hit=max(((*name_match(q,n),n) for q in names for n in [row['legal_name'],*row['names']]),default=(0,'',''))
        if rank:
            extra,comparison=context(row,area,industry)
            results.append({**row,'matched_queries':sorted(q for q in names if any(name_match(q,n)[0] for n in [row['legal_name'],*row['names']])), 'source_kind':'预置候选','entity_type':'品牌集团','auto_match':False,'rank':rank+extra,
                            'basis':f'{basis}：{hit}；{comparison}。请核对门店经营主体。'})
    return results


def lookup(name, area=''):
    name=name.strip()
    if len(name)<2:
        raise ValueError('请填写至少两个字的企业称呼')
    response=requests.get('https://api.gleif.org/api/v1/lei-records',
                          params={'filter[fulltext]':name,'page[size]':10},timeout=15)
    response.raise_for_status()
    matches=[]
    for item in response.json()['data']:
        e=item['attributes']['entity']
        legal=e['legalName']['name']
        names=[legal]+[n['name'] for n in e.get('otherNames',[]) or []]
        hits=[n for n in names if name.casefold() in n.casefold()]
        if not hits:
            continue
        addr=e.get('legalAddress',{})
        place=' '.join(filter(None,[addr.get('country'),addr.get('region'),addr.get('city')]))
        matches.append({'legal_name':legal,'alias':name,'area':place,'industry':'',
                        'source':'https://api.gleif.org/api/v1/lei-records/'+item['id'],
                        'basis':'登记名称或别名包含查询词：'+hits[0]+('；地区字面一致' if area and area in place else '；地区待核对'),
                        'entity_status':e.get('status','')})
    return matches
