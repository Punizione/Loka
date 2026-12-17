"""Byte-preserving Valve material key/value edits for owned resource references."""
from dataclasses import dataclass
from pathlib import PurePosixPath
import re

from .i18n import tr
from .vpk import safe_archive_path

# Texture-valued shader parameters, not scalar flags or proxy variables.
#
TEXTURES=frozenset(('$basetexture $basetexture2 $basetexture3 $basetexture4 $texture1 $texture2 $texture3 $bumpmap $bumpmap2 '
    '$normalmap $detail $detail2 $envmap $envmapmask $envmapmask2 $selfillummask $phongexponenttexture '
    '$lightwarptexture $phongwarptexture $blendmodulatetexture $dudvmap $flowmap $flow_noise_texture '
    '$refracttinttexture $flashlighttexture $ambientocclusiontexture $albedo $compress $stretch '
    '$bumpcompress $bumpstretch $lightmap $emissiveblendbasetexture $emissiveblendtexture '
    '$emissiveblendflowtexture $sheenmap $sheenmapmask $fleshinteriortexture $fleshinteriornoisetexture '
    '$fleshbordertexture1d $fleshnormaltexture $fleshsubsurfacetexture $fleshcubetexture').split())
MATERIALS=frozenset(('include','#include','#base','$fallbackmaterial','$bottommaterial','$underwateroverlay'))
NON_TEXTURES=frozenset(('$surfaceprop','$surfaceprop2','$keywords','$model','$color','$color2'))


@dataclass(frozen=True)
class MaterialToken:
    value: str
    start: int
    end: int
    quoted: bool=False


def encoding(data):
    for codec in ('utf-8-sig','gb18030','latin1'):
        try:data.decode(codec);return 'utf-8' if codec=='utf-8-sig' else codec
        except UnicodeDecodeError:continue


def material_tokens(data):
    codec=encoding(data);tokens=[];i=3 if data.startswith(b'\xef\xbb\xbf') else 0
    while i<len(data):
        if data[i] in b' \t\r\n':i+=1;continue
        if data.startswith(b'//',i):
            end=data.find(b'\n',i);i=len(data) if end<0 else end+1;continue
        if data.startswith(b'/*',i):
            end=data.find(b'*/',i+2)
            if end<0:raise ValueError(tr('VMT 注释未闭合'))
            i=end+2;continue
        start=i
        if data[i]==34:
            i+=1
            while i<len(data):
                if data[i]==34:break
                if data[i]==92 and i+1<len(data) and data[i+1]==34:i+=2
                else:i+=1
            if i==len(data):raise ValueError(tr('VMT 字符串未闭合'))
            tokens.append(MaterialToken(data[start+1:i].decode(codec),start,i+1,True));i+=1
        elif data[i] in b'{}':
            tokens.append(MaterialToken(chr(data[i]),i,i+1));i+=1
        else:
            while i<len(data) and data[i] not in b' \t\r\n{}"':i+=1
            tokens.append(MaterialToken(data[start:i].decode(codec),start,i))
    return tokens,codec


def material_pairs(data):
    tokens,codec=material_tokens(data);pairs=[]
    def block(index,context,nested):
        while index<len(tokens):
            key=tokens[index]
            if not key.quoted and key.value=='}':
                if not nested:raise ValueError(tr('VMT 多余的右花括号'))
                return index+1
            if not key.quoted and key.value.startswith('['):index+=1;continue
            if index+1>=len(tokens):raise ValueError(tr('VMT 键缺少值: {0}', key.value))
            value=tokens[index+1]
            if not value.quoted and value.value=='{':
                if key.value.lower()=='proxies':
                    depth=1;index+=2
                    while index<len(tokens) and depth:
                        token=tokens[index]
                        if not token.quoted:
                            if token.value=='{':depth+=1
                            elif token.value=='}':depth-=1
                        index+=1
                    if depth:raise ValueError(tr('VMT Proxies 花括号未闭合'))
                else:index=block(index+2,context+(key.value.lower(),),True)
            elif not value.quoted and value.value=='}':raise ValueError(tr('VMT 键缺少值: {0}', key.value))
            else:
                pairs.append((key,value,context));index+=2
        if nested:raise ValueError(tr('VMT 花括号未闭合'))
        return index
    block(0,(),False)
    return pairs,codec


def resource_key(value,extension):
    value=value.replace('\\','/').lower()
    if value.startswith(('$', '_rt_','[','{')) or value=='env_cubemap':return None
    if value.startswith('materials/'):value=value[10:]
    if not value.endswith(extension):value+=extension
    try:return safe_archive_path('materials/'+value)
    except ValueError:return None


def resolve_material_reference(key_value,value_text,context,mapping):
    """Return the mapped resource type, archive key and whether its type was inferred."""
    name=key_value.lower()
    if 'proxies' in context:return None,None,False
    kind='.vtf' if name in TEXTURES else '.vmt' if name in MATERIALS else None
    if kind is not None:
        old=resource_key(value_text,kind)
        return (kind,old,False) if old in mapping else (None,None,False)
    if (name.startswith('$') and name not in NON_TEXTURES
            and not re.fullmatch(r'[-+]?\d+(?:\.\d+)?',value_text)):
        kind='.vmt' if value_text.lower().endswith('.vmt') else '.vtf'
        old=resource_key(value_text,kind)
        if old in mapping:return kind,old,True
    return None,None,False


def patch_material_pairs(data,mapping,pairs,codec):
    changes=[];decisions=[]
    for key,value,context in pairs:
        kind,old,inferred=resolve_material_reference(key.value,value.value,context,mapping)
        if old is None:continue
        target=mapping[old].removeprefix('materials/')
        if not value.value.lower().endswith(kind):target=target[:-len(kind)]
        new=('"'+target+'"') if value.quoted or any(c.isspace() for c in target) else target
        changes.append((value.start,value.end,new.encode(codec)))
        decision={'key':key.value,'source':value.value,'target':target}
        if inferred:decision['inferred_parameter']=True
        decisions.append(decision)
    for start,end,new in sorted(changes,reverse=True):data=data[:start]+new+data[end:]
    return data,decisions


def patch_material(data,mapping):
    return patch_material_pairs(data,mapping,*material_pairs(data))


def _nodecal_insertion(data,node,newline,codec):
    closing=node.closing.start
    start=node.opening.end
    prev_nl=max(data.rfind(b'\r',start,closing),data.rfind(b'\n',start,closing))
    entry='"$nodecal" "1"'.encode(codec)
    if prev_nl<0:
        space=b'' if data[closing-1] in b' \t' else b' '
        return closing,closing,space+entry+b' '

    indent=b'\t'
    if node.children:
        first=node.children[0].key.start
        line=max(data.rfind(b'\r',start,first),data.rfind(b'\n',start,first))
        if line>=0:
            indent=re.match(rb'[ \t]*',data[line+1:first]).group()
    if not data[prev_nl+1:closing].strip(b' \t'):
        return prev_nl+1,prev_nl+1,indent+entry+newline
    return closing,closing,newline+indent+entry+newline


def apply_nodecal(data: bytes) -> tuple[bytes, list[dict]]:
    """Disable decals on root shaders while preserving all unrelated bytes."""
    from .vmt_parser import parse_vmt

    doc=parse_vmt(data)
    ending=re.search(rb'\r\n?|\n',data)
    newline=ending.group() if ending else b'\n'
    changes=[];decisions=[]
    for node in doc.nodes:
        if not node.is_block or node.key.value.lower()=='patch':continue
        found=False
        for child in node.children:
            if child.is_block or child.key.value.lower()!='$nodecal':continue
            found=True
            value=child.value
            if value.value.strip()=='1':continue
            changes.append((value.start,value.end,b'"1"' if value.quoted else b'1'))
            decisions.append({'key':child.key.value,'action':'updated','source':value.value,'target':'1'})
        if not found:
            changes.append(_nodecal_insertion(data,node,newline,doc.codec))
            decisions.append({'key':'$nodecal','action':'added','source':None,'target':'1'})
    if not changes:return data,[]
    # All offsets refer to the original document. Assemble once, from the end.
    pieces=[];cursor=len(data)
    for start,end,new in reversed(changes):
        pieces.extend((data[end:cursor],new))
        cursor=start
    pieces.append(data[:cursor])
    after=b''.join(reversed(pieces))
    parse_vmt(after)
    return after,decisions
