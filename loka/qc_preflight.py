"""Prepare conversion-only QC names from indexed MDL facts, before planning.

Do not guess at quote boundaries in malformed QC text. Re-emit a checked copy
from the already decoded descriptors, retaining their exported SMD paths and
subtract/IK decisions. The original QC, SMDs and input binaries stay untouched.
"""
from pathlib import Path
import shutil

from .i18n import tr
from .core.writers.qc import QcFile49
from .core.naming import clean_qc_name, plan_qc_names
from .decompiler import SmdTextWriter
from .weapon_qc import parse_qc, _resource_tokens, _patch


class _PreparedQcWriter(QcFile49):
    def set_up_corrective_subtract_animation_blocks(self):
        # Exported SMDs already embody this setup. Re-selecting an idle after
        # renaming would risk changing its basis without re-exporting the SMD.
        pass

    def _create_animation_smd_relative_path_file_name(self, given, animation_name):
        # Every supplied path here is the actual export, even when its basename
        # resembles a parser-generated placeholder after renaming.
        return given or super()._create_animation_smd_relative_path_file_name(given, animation_name)


def _repair_resources(text,root,model,repairs):
    changes=[];copies={}
    for token in _resource_tokens(text):
        if clean_qc_name(token.value)==token.value:continue
        source=(root/token.value.replace('\\','/')).resolve()
        if not source.is_relative_to(root.resolve()) or not source.is_file():
            raise ValueError(tr('QC 前置校验：资源缺失或越界: {0}', str(source)))
        if source not in copies:
            index=len(copies)
            while True:
                relative=f'loka_qc_assets/resource_{index}'+source.suffix.lower()
                destination=root/relative
                if not destination.exists():break
                index+=1
            destination.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(source,destination);copies[source]=relative
            repairs.append(dict(model=model,kind='resource',original=token.value,repaired=relative))
        changes.append((token.start,token.end,'"'+copies[source]+'"'))
    return _patch(text,changes)


def _checked_qc_path(original: Path) -> Path:
    # StudioMDL treats a dot in the stem as an existing extension.
    return original.with_name(original.stem.replace('.', '_') + '_checked.qc')


def prepare_one_click_qc(qc_path, *, editable):
    """Use the writer's local symbols and retain any post-export MIXED sequences."""
    original = Path(qc_path)
    with original.open(encoding='utf-8-sig', newline='') as handle:
        text = handle.read()
    repairs = []
    text = _repair_resources(text, original.parent, original.stem, repairs)
    if editable or repairs:
        checked = _checked_qc_path(original)
        checked.write_text(text, encoding='utf-8', newline='')
        return checked
    return original


def prepare_conversion_qcs(models):
    """Return ``(model -> checked QC path, repair records)``.

    ``models`` contains ``(model key, completed MdlDecompiler)`` pairs. All
    names are reserved together so a repaired include name cannot shadow a
    distinct valid primary name. Equal original sequence labels across models share a
    mapping, preserving primary-over-include overrides. Local duplicates get
    distinct indexed symbols so none of their motions or layers are discarded.
    """
    models = list(models)
    # A retry (possibly with a different include set) starts from the decoded
    # labels, even though the preceding plan published its names on the MDL.
    for _, dec in models:
        for change in getattr(dec.mdl_file_data, '_qc_preflight_changes', ()):
            setattr(change.item, change.attribute, change.original)
    changes = plan_qc_names((key, dec.mdl_file_data) for key, dec in models)
    by_model = {}
    repairs = []
    for change in changes:
        by_model.setdefault(change.model, []).append(change)
        repairs.append(dict(model=change.model, kind=change.kind, index=change.index,
                            attribute=change.attribute, original=change.original, repaired=change.repaired))

    paths={}
    for model,dec in models:
        original=dec.result.qc_file
        if not original:continue
        original=Path(original);root=original.parent
        overrides = {(id(c.item), c.attribute): c.repaired for c in by_model.get(model, ())}
        if overrides:
            output=SmdTextWriter()
            writer=_PreparedQcWriter(output.write_line,dec.mdl_file_data,dec.vtx_file_data,
                                     dec.phy_file_data,dec.result.model_name,
                                     registry=dec.registry,options=dec.options,qc_names=overrides)
            if dec.result.model_role=='animation_library':writer.write_animation_library()
            else:writer.write_all()
            # SmdTextWriter uses the same CRLF serialization as raw decompile.
            text='\r\n'.join(output.lines)+'\r\n'
        else:text=original.read_text(encoding='utf-8-sig')
        text=_repair_resources(text,root,model,repairs)
        commands=parse_qc(text)
        expected=[overrides.get((id(s), 'theName'), s.theName)
                  for s in dec.mdl_file_data.theSequenceDescs or [] if s.theAnimDescIndexes]
        if [c.name for c in commands if c.kind=='sequence']!=expected:
            raise ValueError(tr('QC 前置校验：sequence 声明与 MDL 索引不符: {0}', model))
        if any(c.kind in ('include','declaresequence','declareanimation') for c in commands):
            raise ValueError(tr('QC 前置校验：含未展开的 include/declare: {0}', model))
        if any(r['model']==model for r in repairs):
            checked = _checked_qc_path(original)
            with checked.open('w',encoding='utf-8',newline='') as handle:handle.write(text)
            paths[model]=checked
        else:paths[model]=original
    # Keep source descriptors intact for re-emission and for retry on failure.
    # Publish the same names to the conversion planner only after validation.
    for model, dec in models:
        dec.mdl_file_data._qc_preflight_changes = by_model.get(model, ())
        for change in dec.mdl_file_data._qc_preflight_changes:
            setattr(change.item, change.attribute, change.repaired)
    return paths,repairs
