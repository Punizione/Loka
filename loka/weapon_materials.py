"""Owned pack material isolation, HUD mapping and independent QC bindings."""
from collections import deque
from dataclasses import dataclass,field
from pathlib import Path,PurePosixPath
import hashlib
import secrets
import re
import os

from .i18n import tr
from .weapon_catalog import get_weapon
from .vpk import safe_archive_path
from .weapon_qc import _tokens,parse_qc,_patch,_resource_tokens
from .material_text import apply_nodecal,patch_material,resource_key,material_pairs,encoding,resolve_material_reference
from .pcf_materials import patch_pcf_materials,pcf_attributes
from .vmt_normalize import normalize_vmt as normalize_vmt_bytes,normalized_material_pairs,patch_normalized_material


def is_hud_material(key):
    return str(key).replace('\\','/').lower().startswith(('materials/vgui/hud/','materials/ping_system/'))


def is_decal_material(key):
    norm=str(key).replace('\\','/').lower()
    return (norm.startswith('materials/') and norm.endswith('.vmt')
            and not norm.startswith(('materials/vgui/hud/','materials/ping_system/','materials/particles/','materials/effects/')))


def _possible_mapping_references(raw,mapping):
    """Match whole resource paths in a VMT whose key/value structure is unreliable."""
    text=raw.decode(encoding(raw)).replace('\\','/').lower()
    hits=set()
    for source in mapping:
        rel=source[10:]
        stem,ext=rel[:-4],rel[-4:]
        if stem not in text:continue
        pattern=r'(?<![\w./$-])(?:materials/)?'+re.escape(stem)+r'(?:'+re.escape(ext)+r')?(?![\w./-])'
        if re.search(pattern,text):hits.add(source)
    return hits


def digest(path):
    with path.open('rb') as handle:return hashlib.file_digest(handle,'sha256').hexdigest()


@dataclass(frozen=True)
class MaterialChange:
    source: Path
    destination: Path
    source_archive: str
    archive_path: str
    source_digest: str
    before: bytes | None
    after: bytes | None
    retain_source: bool=False


@dataclass(frozen=True)
class MaterialQcChange:
    path: Path
    before: bytes
    after: bytes


@dataclass
class MaterialPlan:
    root: Path
    salt: str
    files: list[MaterialChange]=field(default_factory=list)
    qc_edits: list[MaterialQcChange]=field(default_factory=list)
    archive_names: dict[str,str]=field(default_factory=dict)
    decisions: list[dict]=field(default_factory=list)
    bindings: list[dict]=field(default_factory=list)
    resource_checks: dict[Path,str]=field(default_factory=dict)
    warnings: list[str]=field(default_factory=list)
    normalization_repairs: list[dict]=field(default_factory=list)


@dataclass
class MaterialResult:
    salt: str
    file_manifest: list[dict]
    qc_bindings: list[dict]
    reference_edits: list[dict]
    archive_names: dict[str,str]
    warnings: list[str]
    normalization_repairs: list[dict]=field(default_factory=list)


def mesh_materials(path,checks):
    materials=[];checksum=hashlib.sha256()
    with path.open('rb') as handle:
        def lines():
            for raw in handle:
                checksum.update(raw)
                yield raw.decode('utf-8-sig').strip()
        iterator=iter(lines())
        for line in iterator:
            if line!='triangles':continue
            for name in iterator:
                if name=='end':break
                materials.append(name.strip('"'))
                for _ in range(3):
                    vertex=next(iterator,None)
                    if vertex is None or vertex=='end':raise ValueError(tr('SMD triangles 不完整: {0}', path))
            break
        for _ in iterator:pass
    checks[path]=checksum.hexdigest()
    return materials


def _material_name(value):
    value=value.replace('\\','/')
    return value[:-4] if value.lower().endswith('.vmt') else value


def _material_quote(value):
    if any(c in value for c in '"\r\n\x00`'):raise ValueError(tr('QC 材质名称不安全'))
    return '"'+value+'"'


def _resolve_material(name,directories,inventory):
    for directory in directories:
        key=resource_key((directory+'/' if directory else '')+name,'.vmt')
        if key in inventory:return key,directory
    return None,None


def _mesh_reference_edit(path,replacements,checks):
    """Change triangle material lines only; preserve skeleton/vertices bytewise."""
    before=path.read_bytes()
    if hashlib.sha256(before).hexdigest()!=checks[path]:raise ValueError(tr('规划时 mesh 材质来源已修改: {0}', path))
    lines=before.splitlines(keepends=True);offset=0;remaining=0;active=False;changes=[]
    for raw in lines:
        value=raw.decode('utf-8-sig').strip()
        if not active:
            if value=='triangles':active=True
        elif remaining:remaining-=1
        elif value=='end':break
        else:
            old=value.strip('"');new=replacements.get(old.lower(),old)
            if new!=old:
                start=len(raw)-len(raw.lstrip(b' \t'));end=len(raw.rstrip(b' \t\r\n'))
                quoted=raw[start:end].startswith(b'"')
                content=(_material_quote(new) if quoted else new).encode('utf-8')
                changes.append((offset+start,offset+end,content))
            remaining=3
        offset+=len(raw)
    if not changes:return None
    pieces=[];end=0
    for start,stop,new in changes:pieces.extend((before[end:start],new));end=stop
    pieces.append(before[end:])
    return MaterialQcChange(path,before,b''.join(pieces))


def qc_material_bindings(qc,inventory,mapping,checks,*,retained=(),mesh_intents=None,referenced=None):
    before=qc.read_bytes();text=before.decode('utf-8-sig');commands=parse_qc(text)
    directory_commands=[c for c in commands if c.kind=='cdmaterials']
    directories=[c.name.replace('\\','/').strip('/') for c in directory_commands] or ['']
    names=[];meshes={}
    for command in commands:
        if command.kind=='renamematerial':raise ValueError(tr('转换 QC 已存在 renamematerial，需先核对映射'))
        if command.kind in ('body','bodygroup','model','lod','shadowlod'):
            for token in _resource_tokens(command.text):
                if not token.value.lower().endswith('.smd'):continue
                path=(qc.parent/token.value.replace('\\','/')).resolve()
                if not path.is_relative_to(qc.parent) or not path.is_file():raise ValueError(tr('QC mesh 资源越界或缺失'))
                if path not in meshes:meshes[path]=mesh_materials(path,checks)
                names.extend(meshes[path])
        tokens=_tokens(command.text)
        if command.kind=='texturegroup':names.extend(t.value for t in tokens[2:] if t.quoted or t.value not in ('{','}'))
        for index,token in enumerate(tokens):
            if not token.quoted and token.value.lower()=='replacematerial':
                if index+2>=len(tokens):raise ValueError(tr('QC replacematerial 缺少参数'))
                names.extend((tokens[index+1].value,tokens[index+2].value))
    entries={};unknown=False
    for name in names:
        if name.lower() in entries:continue
        found,directory=_resolve_material(name,directories,inventory)
        if found is None:unknown=True;continue
        entries[name.lower()]=dict(name=name,source=found,directory=directory,target=mapping.get(found,found))
    # An unchanged QC can still reach a HUD material through an include.
    if referenced is not None:referenced.update(e['source'] for e in entries.values())
    affected=any(e['source'] in mapping for e in entries.values())
    replacements={};edits=[];bindings=[]
    if affected:
        final_inventory=(set(inventory)-set(mapping))|set(mapping.values())|set(retained)
        proposed=[];fallback=[];possible=True
        for directory in directories:
            group=[e for e in entries.values() if e['directory']==directory]
            moved=[e for e in group if e['source'] in mapping]
            for entry in moved:
                target=entry['target'].removeprefix('materials/').removesuffix('.vmt')
                name=_material_name(entry['name'])
                if target.lower()==name.lower():prefix=''
                elif target.lower().endswith('/'+name.lower()):prefix=target[:-len(name)-1]
                else:possible=False;break
                if prefix not in proposed:proposed.append(prefix)
            if unknown or (not moved and directory) or any(e['source'] not in mapping for e in group):fallback.append(directory)
        new_directories=list(dict.fromkeys(proposed+fallback))
        # An implicit root must stay implicit; never introduce $cdmaterials "".
        if '' in new_directories and new_directories!=directories:possible=False
        if '' in new_directories and not any(c.name=='' for c in directory_commands):
            possible=possible and new_directories==[''] and not directory_commands
        if possible:
            possible=all(_resolve_material(e['name'],new_directories,final_inventory)[0]==e['target'] for e in entries.values())
            possible=possible and all(_resolve_material(n,new_directories,final_inventory)[0] is None
                                     for n in names if n.lower() not in entries)
        if not possible:
            # Real filename/nonuniform-relative-path changes are expressed in
            # conversion copies, retaining the original search-directory order.
            new_directories=directories
            for key,entry in entries.items():
                if entry['source'] not in mapping:continue
                target=entry['target'].removeprefix('materials/').removesuffix('.vmt')
                prefix=(entry['directory']+'/') if entry['directory'] else ''
                if not target.lower().startswith(prefix.lower()):raise ValueError(tr('材质目标无法保留原查找目录: {0}', entry['name']))
                new=target[len(prefix):]
                if _material_name(entry['name']).lower()!=new.lower():replacements[key]=new
            for key,entry in entries.items():
                if _resolve_material(replacements.get(key,entry['name']),new_directories,final_inventory)[0]!=entry['target']:
                    raise ValueError(tr('转换材质引用存在目录冲突: {0}', entry['name']))
            if any(_resolve_material(n,new_directories,final_inventory)[0] is not None for n in names if n.lower() not in entries):
                raise ValueError(tr('转换材质目录覆盖未知外部引用'))
        changes=[];offset=0;directory_index=0
        for command in commands:
            start=text.find(command.text,offset);offset=start+len(command.text);tokens=_tokens(command.text)
            if command.kind=='cdmaterials':
                value=(_material_quote(new_directories[directory_index]+'/') if new_directories[directory_index] else '""') if directory_index<len(new_directories) else None
                if value is None:changes.append((start+tokens[0].start,start+tokens[1].end,''))
                else:changes.append((start+tokens[1].start,start+tokens[1].end,value))
                directory_index+=1
            if command.kind=='texturegroup':
                for token in tokens[2:]:
                    if token.value.lower() in replacements:changes.append((start+token.start,start+token.end,_material_quote(replacements[token.value.lower()])))
            for index,token in enumerate(tokens):
                if not token.quoted and token.value.lower()=='replacematerial':
                    for ref in tokens[index+1:index+3]:
                        if ref.value.lower() in replacements:changes.append((start+ref.start,start+ref.end,_material_quote(replacements[ref.value.lower()])))
        after=(b'\xef\xbb\xbf' if before.startswith(b'\xef\xbb\xbf') else b'')+_patch(text,changes).encode('utf-8')
        extra=new_directories[directory_index:]
        if not directory_commands and new_directories==['']:extra=[]
        if extra:after+=b'\n'+('\n'.join('$cdmaterials '+_material_quote(d+'/') for d in extra)+'\n').encode('utf-8')
        if after!=before:edits.append(MaterialQcChange(qc,before,after))
        for key,entry in entries.items():
            bindings.append(dict(qc=str(qc),source_name=entry['name'],source_archive=entry['source'],
                target_name=_material_name(replacements.get(key,entry['name'])),archive_path=entry['target'],
                search_directories=new_directories,binding_strategy='directories'))
    for path,materials in meshes.items():
        intent={name.lower():_material_name(replacements.get(name.lower(),name)).lower() for name in materials}
        if mesh_intents is not None:
            if path in mesh_intents and mesh_intents[path]!=intent:raise ValueError(tr('共享转换 mesh 需要不同材质引用: {0}', path))
            mesh_intents[path]=intent
        edit=_mesh_reference_edit(path,replacements,checks) if replacements else None
        if edit:edits.append(edit)
    return edits,bindings


def plan_material_conversion(pack_dir,qc_paths,source_id,target_id,*,isolate=False,salt=None,original_names=None,normalize_vmt=False,
                             remove_decals=False):
    get_weapon(source_id);get_weapon(target_id)
    root=Path(pack_dir).resolve()
    if not root.is_dir() or root.name!='pack':raise ValueError(tr('材质转换只能使用独立 pack 目录'))
    qc_paths=[Path(p).resolve() for p in qc_paths]
    for qc in qc_paths:
        if (not qc.is_relative_to(root.parent) or any(qc.is_relative_to(root.parent/name) for name in ('pack','unpack','source'))):
            raise ValueError(tr('材质 QC 必须是工作区独立转换源'))
    salt=(salt or secrets.token_hex(2)) if isolate else ''
    if isolate and not re.fullmatch('[a-f0-9]{4}',salt):raise ValueError(tr('材质目录必须为四位小写十六进制'))
    files={};archive_names={}
    def strict_paths():
        def failed(error):raise OSError(error.errno,tr('VMT 规范化无法读取目录: {0}', error),error.filename) from error
        for directory,directories,filenames in os.walk(root,followlinks=False,onerror=failed):
            for name in directories+filenames:
                path=Path(directory)/name
                if path.is_symlink() or (hasattr(path,'is_junction') and path.is_junction()):raise ValueError(tr('VMT 规范化资源不允许别名路径: {0}', path))
            for name in filenames:yield Path(directory)/name
    for path in strict_paths() if normalize_vmt else root.rglob('*'):
        if not path.is_file():continue
        if not path.resolve().is_relative_to(root):raise ValueError(tr('pack 路径越界'))
        key=safe_archive_path(path.relative_to(root).as_posix()).lower()
        if key in files:raise ValueError(tr('pack 路径大小写冲突'))
        files[key]=path;archive_names[key]=(original_names or {}).get(key,path.relative_to(root).as_posix())
    mapping={}
    for key in files:
        if not key.startswith('materials/') or PurePosixPath(key).suffix not in ('.vmt','.vtf'):continue
        rel=PurePosixPath(key)
        if is_hud_material(key):
            if rel.stem=='icon_'+source_id:
                mapping[key]=(rel.parent/('icon_'+target_id+rel.suffix)).as_posix()
        elif isolate:mapping[key]=(rel.parent/salt/rel.name).as_posix()
    mapping={s:d for s,d in mapping.items() if s!=d}
    destinations=set()
    for source,destination in mapping.items():
        target=root/safe_archive_path(destination)
        if destination in files or destination in destinations:raise ValueError(tr('目标材质/HUD 路径已存在: {0}', destination))
        if not target.resolve().is_relative_to(root):raise ValueError(tr('材质目标路径越界'))
        for parent in target.parents:
            if parent==root:break
            if parent.is_file():raise ValueError(tr('材质目标目录是文件'))
        destinations.add(destination)
    plan=MaterialPlan(root,salt,archive_names=dict(archive_names))
    payloads={};original_payloads={};repair_records={};normalization_errors={}
    def payload(path):
        if path not in payloads:
            raw=path.read_bytes();original_payloads[path]=raw
            after=raw
            if normalize_vmt and path.suffix.lower()=='.vmt':
                try:after,repairs=normalize_vmt_bytes(raw,available_resources=files)
                except ValueError as error:
                    normalization_errors[path]=error.with_traceback(None)
                    repairs=[]
                    name=path.relative_to(root).as_posix()
                    plan.warnings.append(tr('VMT 规范化失败，保留原文供后续引用检查: {0}: {1}', name, error))
                plan.resource_checks[path]=hashlib.sha256(raw).hexdigest()
                for repair in repairs:
                    witness=repair.get('witness_resource')
                    if witness is not None:
                        resource=files[witness]
                        plan.resource_checks[resource]='' if resource.suffix.lower()=='.vtf' else digest(resource)
                if repairs:
                    record={'source_archive':path.relative_to(root).as_posix().lower(),
                        'source_sha256':hashlib.sha256(raw).hexdigest(),'normalized_sha256':hashlib.sha256(after).hexdigest(),
                        'repairs':repairs,'outputs':[]}
                    repair_records[path]=record;plan.normalization_repairs.append(record)
            payloads[path]=after
        return payloads[path]
    def original_digest(path):
        return hashlib.sha256(original_payloads[path]).hexdigest() if path in original_payloads else digest(path)
    if normalize_vmt:
        # Snapshot every VMT, including ambiguous files outside materials/.
        for path in files.values():
            if path.suffix.lower()=='.vmt':payload(path)

    def dependencies(source,candidates,*,retain_hud=False):
        path=files[source]
        data=payload(path)
        if path not in plan.resource_checks:plan.resource_checks[path]=original_digest(path)
        parser=normalized_material_pairs if normalize_vmt and path not in normalization_errors else material_pairs
        try:pairs,_=parser(data)
        except ValueError:
            possible=_possible_mapping_references(data,candidates)
            if retain_hud and possible:
                plan.warnings.append(tr('无法完整核对未修改资源的 HUD 依赖，保留可能引用的旧 HUD 副本: {0}', source))
            return possible
        found=set()
        for key,value,context in pairs:
            _,resource,_=resolve_material_reference(key.value,value.value,context,candidates)
            if resource is not None:found.add(resource)
        return found

    def expand_dependencies(seeds,candidates,*,retain_hud=False):
        found=set(seeds)
        todo=deque(sorted(found))
        while todo:
            source=todo.popleft()
            if not source.endswith('.vmt'):continue
            for dependency in dependencies(source,candidates,retain_hud=retain_hud):
                if dependency not in found:
                    found.add(dependency)
                    todo.append(dependency)
        return found

    vmts={key for key in files if key.startswith('materials/') and key.endswith('.vmt')}
    mapped_vmts=vmts.intersection(mapping)
    check_active=bool(qc_paths and mapping and (mapped_vmts or any(is_hud_material(k) for k in vmts)))
    retained=set();pcf_referenced=set()
    if check_active or (not isolate and mapping):
        for key,path in files.items():
            if not key.endswith('.pcf'):continue
            raw=payload(path)
            plan.resource_checks[path]=original_digest(path)
            try:attributes=pcf_attributes(raw)
            except ValueError:
                # A broken particle table cannot establish active references.
                # Preserve possible old HUD copies when the PCF stays untouched.
                if not isolate:
                    possible={s for s in mapping if PurePosixPath(s).stem.encode() in raw.lower()}
                    if possible:
                        retained.update(possible)
                        plan.warnings.append(tr('无法完整核对未修改资源的 HUD 依赖，保留可能引用的旧 HUD 副本: {0}', key))
                continue
            for attribute in attributes:
                if attribute['key'].lower()!='material':continue
                for value in attribute['values']:
                    reference=resource_key(value,'.vmt')
                    if reference in vmts:pcf_referenced.add(reference)
    if not isolate and mapping:
        retained.update(pcf_referenced.intersection(mapping))
        for key in files:
            if key.endswith('.vmt') and not is_hud_material(key):
                retained.update(dependencies(key,mapping,retain_hud=True))
        retained=expand_dependencies(retained,mapping,retain_hud=True)

    active_vmts=None
    if check_active:
        qc_referenced=set();mesh_intents={};edits_by_path={}
        for qc in qc_paths:
            edits,bindings=qc_material_bindings(qc,files,mapping,plan.resource_checks,retained=retained,
                                                mesh_intents=mesh_intents,referenced=qc_referenced)
            for edit in edits:
                if edit.path in edits_by_path and edits_by_path[edit.path].after!=edit.after:raise ValueError(tr('共享转换源材质编辑冲突'))
                edits_by_path[edit.path]=edit
            plan.bindings.extend(bindings)
        plan.qc_edits.extend(edits_by_path.values())
        hud_vmts={key for key in mapped_vmts if is_hud_material(key)}
        active_vmts=expand_dependencies(qc_referenced | pcf_referenced | hud_vmts,vmts)

    for key,path in files.items():
        destination=mapping.get(key,key);before=None;after=None;decisions=[]
        if key.endswith('.vmt'):
            needs_patch=key.startswith('materials/') and (isolate or is_hud_material(key))
            needs_decal=remove_decals and is_decal_material(key)
            if not needs_patch and not normalize_vmt and not needs_decal:continue
            after=payload(path);before=original_payloads[path]
            parse_failed=False
            if needs_patch and normalize_vmt and path not in normalization_errors:
                after,decisions=patch_normalized_material(after,mapping)
            elif needs_patch:
                try:after,decisions=patch_material(before,mapping)
                except ValueError as parse_error:
                    hits=_possible_mapping_references(before,mapping)
                    if hits and (active_vmts is None or key in active_vmts):
                        reason=normalization_errors.get(path,parse_error)
                        raise ValueError(tr('VMT 无法可靠解析 {0}: {1}，可能引用待移动资源: {2}',
                                            key, reason, ', '.join(sorted(hits)))) from parse_error
                    after=before
                    parse_failed=True
                    reason=tr('未被引用') if hits else tr('未匹配待移动资源')
                    plan.warnings.append(tr('VMT 解析失败，{0}，保留原始字节: {1}: {2}', reason, key, parse_error))
            if needs_decal:
                if parse_failed:
                    plan.warnings.append(tr('去贴花跳过无法解析的 VMT，保留原字节: {0}', key))
                else:
                    try:after,decal_decisions=apply_nodecal(after)
                    except ValueError as decal_error:
                        plan.warnings.append(tr('去贴花跳过无法解析的 VMT，保留原字节: {0}: {1}', key, decal_error))
                    else:decisions.extend(decal_decisions)
        elif isolate and key.endswith('.pcf'):
            before=payload(path);after,decisions=patch_pcf_materials(before,mapping)
        if destination==key and (after is None or after==before):continue
        plan.files.append(MaterialChange(path,files.get(destination,root/destination),key,destination,
            '' if after is None else original_digest(path),before,after,key in retained))
        if path in repair_records:
            repair_records[path]['outputs'].append({'archive_path':destination,'sha256':hashlib.sha256(after).hexdigest()})
        if normalize_vmt and key in retained and key.endswith('.vmt') and payload(path)!=original_payloads[path] and destination!=key:
            # An unchanged ordinary material may still need the old HUD name.
            # Its retained VMT must also receive normalization, without remapping
            # its old dependency path or losing the original rollback snapshot.
            plan.files.append(MaterialChange(path,path,key,key,original_digest(path),original_payloads[path],payload(path),True))
            repair_records[path]['outputs'].append({'archive_path':key,'sha256':hashlib.sha256(payload(path)).hexdigest()})
        if key not in retained:plan.archive_names.pop(key,None)
        plan.archive_names[destination]=destination if destination!=key else archive_names[key]
        plan.decisions.extend(dict(item,material=key) for item in decisions)
    return plan


def apply_material_conversion(plan,*,cancelled=None):
    def check():
        if cancelled and cancelled():raise InterruptedError(tr('材质转换已取消'))
    check()
    for change in plan.files:
        for path in (change.source,change.destination):
            if not path.resolve().is_relative_to(plan.root):raise ValueError(tr('材质修改路径越界'))
        if change.source_digest:
            if digest(change.source)!=change.source_digest:raise ValueError(tr('规划后源材质已修改: {0}', change.source))
        elif not change.source.is_file():raise ValueError(tr('规划后源材质缺失: {0}', change.source))
        if change.source!=change.destination and change.destination.exists():raise ValueError(tr('规划后目标材质路径已存在'))
    for edit in plan.qc_edits:
        if edit.path.read_bytes()!=edit.before:raise ValueError(tr('规划后材质 QC 已修改'))
    for resource,checksum in plan.resource_checks.items():
        if checksum:
            if digest(resource)!=checksum:raise ValueError(tr('规划后 mesh 材质来源已修改: {0}', resource))
        elif not resource.is_file():raise ValueError(tr('规划后材质佐证资源缺失: {0}', resource))
    written=[];moved=[];edited=[];deleted=[]
    try:
        for change in plan.files:
            check();change.destination.parent.mkdir(parents=True,exist_ok=True)
            if change.source==change.destination:
                written.append(change);change.destination.write_bytes(change.after)
            elif change.after is not None:
                with change.destination.open('xb') as target:
                    written.append(change)
                    target.write(change.after)
            elif not change.retain_source:
                if change.destination.exists():raise FileExistsError(tr('目标材质路径已存在: {0}', change.destination))
                os.rename(change.source,change.destination)
                moved.append(change)
            else:
                with change.destination.open('xb') as target:
                    written.append(change)
                    with change.source.open('rb') as source:
                        while data:=source.read(1024*1024):check();target.write(data)
        for edit in plan.qc_edits:
            check();edited.append(edit);edit.path.write_bytes(edit.after)
        for change in plan.files:
            if change.source!=change.destination and not change.retain_source and change.after is not None:
                check();change.source.unlink();deleted.append(change)
    except BaseException as failure:
        errors=[];restore_failed=set()
        for edit in reversed(edited):
            try:
                if edit.path.read_bytes()!=edit.before:edit.path.write_bytes(edit.before)
            except BaseException as error:errors.append(str(error))
        for change in reversed(deleted):
            try:change.source.write_bytes(change.before)
            except BaseException as error:
                restore_failed.add(change.source)
                errors.append(tr('{0}；保留工作副本: {1}', error, change.destination))
        for change in reversed(moved):
            try:os.rename(change.destination,change.source)
            except BaseException as error:
                restore_failed.add(change.source)
                errors.append(tr('{0}；保留工作副本: {1}', error, change.destination))
        for change in reversed(written):
            try:
                if change.source==change.destination:change.source.write_bytes(change.before)
                elif change.source not in restore_failed and change.destination.exists():change.destination.unlink()
            except BaseException as error:errors.append(str(error))
        if errors:failure.add_note(tr('材质回滚未完全成功: {0}', '; '.join(errors)))
        raise
    manifest=[{'source_file':str(c.source),'file':str(c.destination),'source_archive':c.source_archive,'archive_path':c.archive_path,
               'retained_source':c.retain_source} for c in plan.files]
    return MaterialResult(plan.salt,manifest,plan.bindings,plan.decisions,plan.archive_names,plan.warnings,plan.normalization_repairs)
