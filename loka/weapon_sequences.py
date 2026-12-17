"""Official firearm slots and Activity-based planning; source SMDs stay unchanged."""
from dataclasses import dataclass, replace
from functools import lru_cache
from fractions import Fraction
import json
import math
import re
from pathlib import Path
from typing import Iterable
from .i18n import tr
from .weapon_ads import is_ads_or_mixed_activity
from .fps_values import round_fps, scaled_fps


@dataclass(frozen=True)
class OfficialSlot:
    index: int
    name: str
    activity: str
    semantic: str
    layer: bool
    hidden: bool
    loop: bool
    unused: bool
    end_frame: int | None
    frame_count: int | None
    fps: float | None
    flexible: bool


@dataclass(frozen=True)
class WeaponProfile:
    id: str
    slots: tuple[OfficialSlot, ...]


@lru_cache(maxsize=1)
def _profiles():
    data=json.loads((Path(__file__).parent/'data/weapon_sequences.json').read_text(encoding='utf-8'))
    return {key:WeaponProfile(key,tuple(OfficialSlot(**s) for s in value['sequences']))
            for key,value in data['profiles'].items()}


def get_profile(id: str) -> WeaponProfile:
    try:return _profiles()[id]
    except KeyError as error:raise ValueError(tr('没有官方序列配置: {0}', id)) from error


@dataclass(frozen=True)
class SourceAnimation:
    name: str
    frame_count: int
    fps: float
    delta: bool = False


@dataclass(frozen=True)
class SourceSequence:
    name: str
    activity: str
    frame_count: int
    fps: float
    loop: bool = False
    animation_references: tuple[SourceAnimation, ...] = ()
    # Label before QC name repair; playback roles must survive a renamed symbol.
    original_name: str | None = None
    dependencies: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlannedSequence:
    name: str
    activity: str
    source: SourceSequence | None
    fps: float
    numframes: int | None
    placeholder: bool
    official_index: int | None
    inferred_source_activity: str | None = None
    source_layer: bool | None = None
    source_visible: bool | None = None
    source_reference_index: int | None = None
    idle_fallback: bool = False
    # Scale each original reference's effective FPS, independent of its length.
    fps_scale: float | None = None
    # Preserve actual authored reference rates for the six helper semantics.
    preserve_source_fps: bool = False
    # Exact original official timing ratio; fps_scale is a reporting float only.
    fps_scale_ratio: tuple[int, int] | None = None
    # Ordered source clips and native layer helpers for a composed reload.
    reload_parts: tuple[SourceSequence, ...] = ()
    reload_helpers: tuple[str, ...] = ()
    reload_helper: bool = False
    source_sequence_map: tuple[tuple[str, str], ...] = ()
    # Rebuilt body: one animation reference only, no inherited loop or events.
    reference_only: bool = False


@dataclass(frozen=True)
class SequencePlan:
    sequences: tuple[PlannedSequence, ...]
    warnings: tuple[str, ...]
    missing_actions: tuple[str, ...]
    excluded_sequences: tuple[str, ...] = ()
    keep_ads: bool = True
    excluded_fire_sequences: tuple[str, ...] = ()
    # (sequence, source, fps) rows whose source reference rates were kept on purpose.
    fps_preserved: tuple[tuple[str, str, float], ...] = ()
    # Reload rows fed by the melee item-pickup loop instead of a firearm reload.
    reload_substitutes: tuple[str, ...] = ()
    # Reload rows fed by the idle animation reference when the source has no item loop.
    reload_fallbacks: tuple[str, ...] = ()
    # Spared melee actions rewritten onto the target playback layer:
    # (sequence, source activity, new activity, reason).
    act_conversions: tuple[tuple[str, str, str, str], ...] = ()


_ACTIONS={
    'IDLE':'idle','DEPLOY':'deploy','PRIMARYATTACK':'fire','SHOOT':'fire',
    'SECONDARYATTACK':'fire_left','RELOAD':'reload','RELOAD_EMPTY':'reload_empty',
    'RELOAD_LOOP':'reload_loop','RELOAD_END':'reload_end','MELEE':'melee',
    'DRYFIRE':'fire_last','DRYFIRE_LEFT':'fire_last_left','IDLE_LOWERED':'dry_idle',
    'HELPINGHAND_EXTEND':'helping_hand_extend','HELPINGHAND_LOOP':'helping_hand_loop',
    'HELPINGHAND_RETRACT':'helping_hand_retract','ITEMPICKUP_EXTEND':'item_extend',
    'ITEMPICKUP_LOOP':'item_loop','ITEMPICKUP_RETRACT':'item_retract',
}

_IDLE_HELPER_ACTIONS=frozenset(('helping_hand_extend','helping_hand_loop','helping_hand_retract',
                               'item_extend','item_loop','item_retract'))

# Melee attack motion: semantic first, Activity second (crowbar swings as
# ACT_VM_PRIMARYATTACK, knife layers as ACT_VM_HITRIGHT_LAYER).
_MELEE_ATTACK_SEMANTICS=frozenset(('attack','attack_center','attack_left','attack_right','attack_hard'))
_MELEE_ATTACK_ACTIVITIES=frozenset(('ACT_VM_HITCENTER','ACT_VM_HITLEFT','ACT_VM_HITRIGHT',
                                    'ACT_VM_HITCENTER_LAYER','ACT_VM_HITLEFT_LAYER',
                                    'ACT_VM_HITRIGHT_LAYER','ACT_VM_SHOOT_LAYER',
                                    'ACT_VM_SWINGHARD','ACT_VM_PRIMARYATTACK'))


def _attack_motion(slot,row):
    if slot is not None and slot.semantic in _MELEE_ATTACK_SEMANTICS:return True
    activities={(row.activity or '').upper(),(row.source.activity if row.source else '').upper()}
    return bool(activities & _MELEE_ATTACK_ACTIVITIES)


def _helper_idle_motion(source,slot):
    """Borrow one absolute idle animation, rather than the idle blend sequence."""
    if source is None:return None,None
    references=source.animation_references
    if not references:return replace(source,loop=slot.loop),0
    candidates=[i for i,a in enumerate(references) if not a.delta]
    if not candidates:return None,None
    named=[i for i in candidates if re.search(r'(?:^|[/_.\\])idle(?:$|[_.\\0-9])',references[i].name.lower().lstrip('@'))]
    index=(named or candidates)[0];animation=references[index]
    if animation.frame_count<1 or not math.isfinite(animation.fps) or animation.fps<=0:
        raise ValueError(tr('idle 来源动画帧数/FPS 无效: {0}', animation.name))
    return replace(source,frame_count=animation.frame_count,fps=animation.fps,loop=slot.loop),index


def _misassigned_idle_raw(source, profile):
    # Only a named, officially Activity-free raw idle justifies overriding an
    # explicit ordinary Activity. Position alone cannot distinguish a renamed
    # real idle or an authored alternative; ADS/MIXED keep their own policy.
    if not source.activity.upper().startswith('ACT_VM_'):
        return None
    return next((s for s in profile.slots if s.name.lower()==source.name.lower()
                 and s.semantic=='idle_raw' and not s.activity), None)


def _idle_raw_correction_warnings(sources, profile):
    return [tr('修正官方无 Activity 的原始 idle {0}: 移除误加的 {1}。', s.name, s.activity)
            for s in sources if _misassigned_idle_raw(s, profile) is not None]


def _classify(source, profile, index):
    if profile.id=='hunting_rifle' and index in (12,13):
        return 'reload_empty',index==13,True
    from .weapon_catalog import MELEE_IDS
    if profile.id in MELEE_IDS:
        from .weapon_melee_sequences import classify_melee
        return classify_melee(source,profile,index)
    raw=_misassigned_idle_raw(source,profile)
    if raw is not None:return raw.semantic,raw.layer,raw.unused
    if not source.activity:
        helper=next((s for s in profile.slots if s.name.lower()==source.name.lower()
                     and s.semantic in _IDLE_HELPER_ACTIONS and not s.activity),None)
        if helper:return helper.semantic,helper.layer,helper.unused
        if index>=len(profile.slots):return '',False,True
        slot=profile.slots[index]
        return slot.semantic,slot.layer,slot.unused
    named=next((s for s in profile.slots if s.name.lower()==source.name.lower()),None)
    if named and named.activity.upper()==source.activity.upper():
        return named.semantic,named.layer,named.unused
    activity=source.activity.upper()
    unused=next((s for s in profile.slots if s.unused and s.activity and s.activity==activity),None)
    if unused:return unused.semantic,unused.layer,True
    layer=activity.endswith('_LAYER')
    ads=re.match(r'^(?:MIXED_)?ACT_(?:PRIMARY|SECONDARY|TERTIARY|FOURTH)_VM_(.+)$',activity)
    if ads:
        a=ads[1]
        layer=True
    else:a=activity.removeprefix('MIXED_').removeprefix('ACT_VM_').replace('_SNIPER','')
    if a.endswith('_LAYER'):a=a[:-6]
    return _ACTIONS.get(a,''),layer,False


def _extra_activity(activity):
    return activity.upper().startswith(('ACT_PRIMARY_VM_','ACT_SECONDARY_VM_','ACT_TERTIARY_VM_',
                                'ACT_FOURTH_VM_','MIXED_ACT_'))


def _dual_pistol_fire_alternative(source,target,action,layer):
    """Keep surplus shots playable as primary fire in their original state."""
    if action not in ('fire','fire_left'):return None
    activity=source.activity.upper()
    domain=re.match(r'^(?:MIXED_)?ACT_(?:PRIMARY|SECONDARY|TERTIARY|FOURTH)_VM_',activity)
    if domain:layer=True
    compatible=next((slot for slot in target.slots if slot.semantic=='fire'
                     and slot.layer==layer and not slot.unused),None)
    if compatible is None:return None
    if domain:activity=domain[0]+'PRIMARYATTACK'
    else:activity=('MIXED_' if activity.startswith('MIXED_ACT_VM_') else '')+compatible.activity
    return activity,compatible,layer


def _timing(source,slot):
    if source is None:return slot.fps or 30.0,None
    if source.loop:return source.fps,None
    timed=(slot.end_frame is not None and slot.end_frame>0 and slot.fps is not None
           and not slot.flexible and slot.semantic!='look_poses')
    if not timed:return source.fps,None
    if source.frame_count==1:return source.fps,None
    # End Frame is zero-based; duration is end_frame / FPS, not frame_count / FPS.
    return Fraction(source.frame_count-1)*Fraction(str(slot.fps))/Fraction(str(slot.end_frame)),None


def target_timing_slot(profile,slot):
    # Hunting-rifle empty slots have no independent official duration. When
    # populated with a real donor, use its ordinary reload timer for both slots.
    if profile.id=='hunting_rifle' and slot.index in (12,13):
        timer=next(s for s in profile.slots if s.semantic=='reload' and not s.layer and not s.unused)
        return replace(slot,unused=False,end_frame=timer.end_frame,fps=timer.fps,flexible=timer.flexible)
    return slot


def _static_timing_warning(source,slot):
    if source and source.frame_count==1 and not source.loop and slot.end_frame and slot.end_frame>0 and slot.fps and not slot.flexible and slot.semantic!='look_poses':
        return tr('{0} 来源 {1} 为单帧，无法用 FPS 表示目标时长；保留单帧和原 FPS。', slot.name, source.name)
    return None


def _timer_slot(slot,profile):
    """A usable paired layer owns visible events; viewer-hidden is not semantics."""
    if slot.layer or slot.index+1>=len(profile.slots):return False
    partner=profile.slots[slot.index+1]
    return partner.layer and (not partner.unused or profile.id=='hunting_rifle' and partner.index==13) and partner.semantic==slot.semantic


def plan_sequences(sources: Iterable[SourceSequence], source_id: str, target_id: str, *, keep_ads=True, fps_match=False, exclude_inspect_fps=False, reload_loop_count=1, melee_attack_fps_preserve=False, melee_reload_fps_preserve=False) -> SequencePlan:
    if type(reload_loop_count) is not int or reload_loop_count<0:
        raise ValueError(tr('换弹 Loop 次数必须为非负整数'))
    sources=tuple(sources)
    plan=_plan_sequences(sources,source_id,target_id,keep_ads=keep_ads)
    from .weapon_reload import compose_reload_plan
    plan=compose_reload_plan(plan,sources,source_id,target_id,reload_loop_count)
    source_profile=get_profile(source_id);target_profile=get_profile(target_id)
    from .weapon_catalog import MELEE_IDS,SHOTGUN_IDS
    # Feature scope: only a melee to melee conversion keeps authored attack rates.
    melee_preserve=bool(melee_attack_fps_preserve and source_id in MELEE_IDS and target_id in MELEE_IDS)
    reload_preserve=bool(melee_reload_fps_preserve and source_id in MELEE_IDS
                         and target_id not in MELEE_IDS and target_id not in SHOTGUN_IDS)
    shotgun_match=fps_match and source_id in SHOTGUN_IDS and target_id in SHOTGUN_IDS
    indexes={s.name.lower():i for i,s in enumerate(sources)}
    rows=[];warnings=list(plan.warnings);preserved=list(plan.fps_preserved)
    for row in plan.sequences:
        if row.official_index is None and not row.activity and not row.inferred_source_activity:
            rows.append(replace(row,fps=round_fps(row.fps)));continue
        slot=target_profile.slots[row.official_index] if row.official_index is not None else None
        source=row.source
        semantic=(slot.semantic if slot else _ACTIONS.get(
            _normalized_timing_activity(row.activity or row.inferred_source_activity or '').removeprefix('ACT_VM_').removesuffix('_LAYER'),''))
        if (reload_preserve and source is not None and row.name not in plan.reload_fallbacks
                and _reload_fps_playback(row.activity)):
            fps=round_fps(source.fps)
            rows.append(replace(row,fps=fps,numframes=None,fps_scale=None,fps_scale_ratio=None,
                                preserve_source_fps=True))
            preserved.append((row.name,source.name,fps));continue
        if row.preserve_source_fps:
            rows.append(replace(row,fps=round_fps(row.fps)));continue
        if melee_preserve and source is not None and _attack_motion(slot,row):
            fps=round_fps(source.fps)
            rows.append(replace(row,fps=fps,fps_scale=None,fps_scale_ratio=None,preserve_source_fps=True))
            preserved.append((row.name,source.name,fps));continue
        if exclude_inspect_fps and source is not None and semantic in _IDLE_HELPER_ACTIONS:
            rows.append(replace(row,fps=round_fps(source.fps),fps_scale=None,preserve_source_fps=True));continue
        shotgun_loop=shotgun_match and semantic=='reload_loop'
        if row.reload_parts or not fps_match or (not shotgun_loop and 'LAYER' not in row.activity.upper()):
            rows.append(replace(row,fps=round_fps(row.fps)));continue
        reason=None
        if source is None:reason=tr('占位动作')
        elif source.loop and not shotgun_loop:reason=tr('循环动作')
        elif source.frame_count<=1:reason=tr('单帧动作')
        else:
            timing_source=source
            activity=row.activity
            timer_fraction=_official_timer_fraction
            if shotgun_loop:
                # Even a borrowed clip uses the output role's timer in both profiles.
                activity=activity or row.inferred_source_activity or ''
                timing_source=replace(source,activity=activity)
                timer_fraction=_slot_duration_fraction
            source_slot=_official_timing_slot(
                timing_source,source_profile,indexes.get(source.name.lower(),0),timer_fraction)
            target_slot=slot or _official_timing_slot(
                replace(source,name='__loka_target',original_name=None,activity=activity),
                target_profile,0,timer_fraction)
            source_time=timer_fraction(source_slot,source_profile)
            target_time=timer_fraction(target_slot,target_profile)
            if source_time is None:reason=tr('缺少可靠的源官方计时基准')
            elif target_time is None:reason=tr('缺少可靠的目标官方计时基准')
            else:
                scale=source_time/target_time
                ratio=(scale.numerator,scale.denominator)
                row=replace(row,fps=scaled_fps(source.fps,*ratio),fps_scale=float(scale),fps_scale_ratio=ratio)
        if reason:warnings.append(tr('FPS匹配 {0}: {1}，回退原换算规则。', row.name, reason))
        rows.append(replace(row,fps=round_fps(row.fps)))
    return replace(plan,sequences=tuple(rows),warnings=tuple(warnings),fps_preserved=tuple(preserved))


def _normalized_timing_activity(activity):
    activity=activity.upper().removeprefix('MIXED_')
    for prefix in ('ACT_PRIMARY_VM_','ACT_SECONDARY_VM_','ACT_TERTIARY_VM_','ACT_FOURTH_VM_'):
        if activity.startswith(prefix):activity='ACT_VM_'+activity[len(prefix):];break
    return activity.replace('_SNIPER','').replace('ACT_VM_SHOOT','ACT_VM_PRIMARYATTACK')


def _reload_fps_playback(activity):
    normalized=_normalized_timing_activity(activity)
    if normalized=='ACT_VM_RELOAD_LAYER':return True
    # ADS reloads are playback even when their Activity omits the _LAYER
    # suffix, including reloads donated by melee ADS inspect animations.
    return (_extra_activity(activity) and
            (normalized=='ACT_VM_RELOAD' or normalized.startswith('ACT_VM_RELOAD_')))


def _official_timing_slot(source,profile,index,timer_fraction):
    labels={source.name.lower(),(source.original_name or source.name).lower()}
    activity=_normalized_timing_activity(source.activity)
    named=next((s for s in profile.slots if s.name.lower() in labels and
                (not activity or _normalized_timing_activity(s.activity)==activity)),None)
    if named:return named
    if not activity:
        return profile.slots[index] if index<len(profile.slots) else None
    candidates=[s for s in profile.slots if _normalized_timing_activity(s.activity)==activity and not s.unused]
    if not candidates:return None
    # Repeated Activity slots are safe only when their official timers agree.
    durations={timer_fraction(s,profile) for s in candidates}
    return candidates[0] if len(durations)==1 and None not in durations else None


def _official_timer_duration(slot,profile):
    duration=_official_timer_fraction(slot,profile)
    return float(duration) if duration is not None else None


def _official_timer_fraction(slot,profile):
    if slot is None:return None
    if slot.layer:
        # The preceding non-layer owns timing, even if a melee pair has different semantics.
        if slot.index<1:return None
        slot=profile.slots[slot.index-1]
        if slot.layer:return None
    if slot.loop:return None
    return _slot_duration_fraction(slot,profile)


def _slot_duration_fraction(slot,_profile):
    """Duration of this slot itself, including independently timed shotgun loops."""
    if slot is None or slot.unused or slot.flexible or not slot.end_frame or not slot.fps:return None
    if not math.isfinite(slot.end_frame) or not math.isfinite(slot.fps):return None
    duration=Fraction(str(slot.end_frame))/Fraction(str(slot.fps))
    return duration if math.isfinite(float(duration)) and duration>0 else None


def _unofficial_blank_indices(sources,source_profile):
    # A referenced helper can be inserted inside the official prefix. Known
    # official names there still use positional inference.
    referenced={name.lower() for s in sources for name in s.dependencies}
    official_names={slot.name.lower() for slot in source_profile.slots}
    helpers={i for i,s in enumerate(sources) if not s.activity and s.name.lower() in referenced
             and s.name.lower() not in official_names}
    return helpers|{i for i,s in enumerate(sources) if not s.activity and i>=len(source_profile.slots)}


def _reserve_sequence_name(original,reserved):
    name=original;counter=1
    while name.lower() in reserved:
        name=f'{original}_variant_{counter}';counter+=1
    reserved.add(name.lower())
    return name


def _full_sources(rows):
    return [row.source for row in rows if row.source is not None
            and not row.reference_only and not row.idle_fallback]


def _append_unofficial_blank(rows,sources,unofficial_blank,reserved):
    represented={s.name.lower() for s in _full_sources(rows)}
    for i in sorted(unofficial_blank):
        source=sources[i]
        if source.name.lower() in represented:continue
        name=_reserve_sequence_name(source.name,reserved)
        represented.add(source.name.lower())
        rows.append(PlannedSequence(name,'',source,source.fps,None,False,None,None,False))


def _retain_sequence_dependencies(rows, sources, warnings, *, excluded=()):
    """Retain symbols reached from full surviving sequences in either planner.

    A borrowed idle/reference-only row has no authored layers. If the same
    source also survives as a full row, that row still owns its dependencies.
    """
    rows=list(rows);sources=tuple(sources);warnings=list(warnings)
    blocked=set(excluded)
    available={source.name.lower():i for i,source in reversed(tuple(enumerate(sources)))}
    pending=_full_sources(rows)
    represented={source.name.lower() for source in pending}
    reserved={row.name.lower() for row in rows}
    visited=set()
    while pending:
        source=pending.pop();key=source.name.lower()
        if key in visited:continue
        visited.add(key)
        for dependency in source.dependencies:
            index=available.get(dependency.lower())
            if index is None:raise ValueError(tr('sequence {0} 引用了不存在的 sequence: {1}', source.name, dependency))
            if index in blocked:continue
            child=sources[index];pending.append(child)
            if child.name.lower() in represented:continue
            if not child.name or any(c in child.name for c in '\r\n\x00"'):
                raise ValueError(tr('无效的依赖 sequence 名称: {0}', repr(child.name)))
            if child.frame_count<1 or not math.isfinite(child.fps) or child.fps<=0:
                raise ValueError(tr('sequence 帧数/FPS 无效: {0}', child.name))
            name=_reserve_sequence_name(child.name,reserved)
            represented.add(child.name.lower())
            rows.append(PlannedSequence(name,child.activity,child,child.fps,None,False,None,
                                        source_layer=False))
    return rows,warnings


def _plan_sequences(sources: Iterable[SourceSequence], source_id: str, target_id: str, *, keep_ads=True) -> SequencePlan:
    source_profile=get_profile(source_id);target=get_profile(target_id)
    from .weapon_catalog import MELEE_IDS,SHOTGUN_IDS
    if source_id in MELEE_IDS:
        if target_id in MELEE_IDS:
            from .weapon_melee_sequences import plan_melee_sequences
            return plan_melee_sequences(sources,source_profile,target,keep_ads=keep_ads)
        if target_id in SHOTGUN_IDS:raise ValueError(tr('近战武器不能转为霰弹枪'))
    elif target_id in MELEE_IDS:
        raise ValueError(tr('枪械武器不能转为近战武器'))
    sources=tuple(sources)
    unofficial_blank=_unofficial_blank_indices(sources,source_profile)
    ads_excluded={i for i,s in enumerate(sources) if not keep_ads and is_ads_or_mixed_activity(s.activity)}
    names=set()
    for i,s in enumerate(sources):
        if i in ads_excluded:continue
        if not s.name or any(c in s.name for c in '\r\n\x00"') or s.name.lower() in names:
            raise ValueError(tr('无效或重复的 sequence 名称: {0}', repr(s.name)))
        if s.frame_count<1 or not math.isfinite(s.fps) or s.fps<=0:
            raise ValueError(tr('sequence 帧数/FPS 无效: {0}', s.name))
        names.add(s.name.lower())
    classified=[('',False,True) if i in unofficial_blank else _classify(s,source_profile,i)
                for i,s in enumerate(sources)]
    dual_to_other=source_id=='dual_pistol' and target_id!='dual_pistol'
    if dual_to_other:
        # Explicit last-shot Activities are layers even without a _LAYER suffix;
        # Activity-free official last-shot timers retain their base role.
        timers={slot.name.lower():(slot.semantic,slot.layer,slot.unused) for slot in source_profile.slots
                if slot.semantic in ('fire_last','fire_last_left') and not slot.activity}
        for i,source in enumerate(sources):
            if i in unofficial_blank:continue
            action,layer,unused=classified[i]
            if not source.activity:classified[i]=timers.get(source.name.lower(),classified[i])
            elif action in ('fire_last','fire_last_left'):classified[i]=(action,True,unused)
    used=set();result=[];missing=[]
    warnings=_idle_raw_correction_warnings(sources,source_profile)
    official_sources={i for i,s in enumerate(sources) if
        (not s.activity and i<len(source_profile.slots))
        or _misassigned_idle_raw(s,source_profile) is not None or any(
            p.name.lower()==s.name.lower() and p.activity.upper()==s.activity.upper()
            for p in source_profile.slots)}
    ordinary_sources={i for i,source in enumerate(sources) if i not in unofficial_blank
                      and i not in ads_excluded and not _extra_activity(source.activity)}
    def common_motion(action,prefer_layer):
        for layer in (prefer_layer,not prefer_layer):
            candidates=[i for i,(a,l,u) in enumerate(classified) if i in ordinary_sources
                        and a==action and l==layer and not u]
            if candidates:
                return next((i for i in candidates if i in official_sources),candidates[0])
        return None
    melee_map=None;melee_helpers=None
    if source_id in MELEE_IDS:
        from . import weapon_melee_to_firearm as melee_helpers
        melee_map=melee_helpers.build_map(sources,source_profile,eligible=ordinary_sources)
        for index,role in melee_map.overrides.items():classified[index]=role
        warnings.extend(melee_map.warnings)
    dual_reuse=target_id=='dual_pistol' and source_id!='dual_pistol'
    pistol_target=target_id in ('pistol','dual_pistol','pistol_magnum')
    reused={action:common_motion(action,action!='idle') for action in ('fire','idle','reload')}
    if melee_map is not None and melee_map.fire_timer is not None:reused['fire']=melee_map.fire_timer
    fallback={'reload_empty':'reload','fire_last':'fire','fire_left':'fire',
              'fire_last_left':'fire','dry_idle':'idle','idle_raw':'idle'}
    reload_substitutes=[];reload_fallbacks=[];act_conversions=[]
    for slot in target.slots:
        source=None;chosen=None;idle_fallback=False;reference_index=None;reference_only=False
        playback_preserve=False
        # A melee source has no reload motion: the item pickup loop supplies the
        # animation reference only, so its loop flag and events never carry over.
        if melee_map is not None and not slot.unused and slot.semantic.startswith('reload'):
            donor=melee_helpers.reload_source_index(classified,slot.layer,eligible=ordinary_sources)
            if donor is not None:
                chosen=donor
                source,reference_index=melee_helpers.borrow_animation(
                    melee_helpers.reload_motion(sources[donor]))
                reference_only=True
                reload_substitutes.append(slot.name)
            else:
                # Official profiles without an item loop still convert: the idle
                # animation reference supplies the reload motion instead.
                idle=reused.get('idle')
                borrowed=None
                if idle is not None:
                    borrowed,reference_index=_helper_idle_motion(sources[idle],slot)
                if borrowed is not None:
                    chosen=idle;source=borrowed;reference_only=True
                    reload_fallbacks.append(slot.name)
                    warnings.append(tr('{0} 缺少近战 item_pick_loop，改用 idle 动作引用 {1}。', slot.name, borrowed.name))
                else:
                    warnings.append(tr('{0} 缺少近战 item_pick_loop 且没有可借用的 idle 动画引用，换弹槽无法填充。', slot.name))
        reuse_action=('fire' if slot.semantic in ('fire','fire_left','fire_last','fire_last_left')
                      else 'idle' if slot.name in ('dry_right_idle','dry_right_idle_layer') else None) if dual_reuse else None
        # Missing pistol specials share one physical ordinary motion across the
        # timer/layer pair. Authored dedicated specials and extra motions survive.
        if reuse_action is None and ((pistol_target and slot.semantic=='reload_empty')
                                    or (target_id=='pistol' and slot.semantic=='fire_last')):
            if common_motion(slot.semantic,slot.layer) is None:
                reuse_action=fallback[slot.semantic]
        if source is None and reuse_action:
            chosen=reused[reuse_action]
            if chosen is not None:
                source=sources[chosen]
                if classified[chosen][:2]==(slot.semantic,slot.layer):used.add(chosen)
                if reuse_action=='idle':
                    idle,reference_index=_helper_idle_motion(source,slot)
                    if idle is not None:source=idle
        elif source is None and target_id=='hunting_rifle' and slot.index in (12,13):
            chosen=common_motion('reload_empty',slot.layer)
            if chosen is not None:
                source=sources[chosen];used.add(chosen)
        elif source is None and not slot.unused:
            actions=[slot.semantic]
            if slot.semantic in fallback:actions.append(fallback[slot.semantic])
            for action in actions:
                candidates=[i for i,(a,l,u) in enumerate(classified) if i in ordinary_sources and a==action and l==slot.layer and not u]
                if not candidates and slot.semantic not in _IDLE_HELPER_ACTIONS:
                    candidates=[i for i,(a,l,u) in enumerate(classified) if i in ordinary_sources and a==action and not u]
                if candidates:
                    core=[i for i in candidates if i in official_sources]
                    pool=core or candidates
                    # Repeated official slots reuse a base; authored alternatives stay at the tail.
                    preferred=next((i for i in core if sources[i].name.lower()==slot.name.lower()),pool[0])
                    chosen=preferred;source=sources[chosen]
                    # Borrowing a visible layer for a timer or a different action does not consume it.
                    if classified[chosen][:2]==(slot.semantic,slot.layer):used.add(chosen)
                    break
        if (source is None and melee_map is not None and not slot.unused
                and slot.semantic in ('melee','melee_layer') and melee_map.fire_timer is not None):
            chosen=melee_map.fire_timer;source=sources[chosen]
            warnings.append(tr('{0} 缺少近战推击来源，复用击打组 {1}。', slot.name, source.name))
        if source is None and not slot.unused and slot.semantic in _IDLE_HELPER_ACTIONS:
            chosen=reused['idle']
            source,reference_index=_helper_idle_motion(sources[chosen] if chosen is not None else None,slot)
            idle_fallback=source is not None
            if idle_fallback:warnings.append(tr('{0} 缺少辅助动作，复用 {1} 的 idle 动画引用 {2}。', slot.name, source.name, reference_index))
        if source is None and not slot.unused and slot.semantic not in ('look_poses','idle_raw'):
            missing.append(slot.name)
        fps,numframes=_timing(source,target_timing_slot(target,slot) if source is not None else slot)
        notice=_static_timing_warning(source,slot)
        if notice:warnings.append(notice)
        # A melee attack playback layer keeps the authored rate while the paired
        # timer follows the official duration; borrowed unrelated motion cannot.
        if melee_map is not None and source is not None and not slot.unused and melee_helpers.is_attack_playback(slot):
            if chosen in (melee_map.fire_playback,melee_map.fire_timer):
                fps=round_fps(source.fps);numframes=None;playback_preserve=True
            else:
                warnings.append(tr('{0} 播放层来源 {1} 无法保留原 FPS，回退计时层 FPS。', slot.name, source.name))
        inferred=source_profile.slots[chosen].activity if source is not None and not source.activity and chosen<len(source_profile.slots) else None
        activity=slot.activity
        result.append(PlannedSequence(slot.name,activity,source,fps,numframes,
                                      source is None,slot.index,inferred,
                                      classified[chosen][1] if source is not None else None,
                                      source_reference_index=reference_index if reference_index is not None else 0 if source is not None and reuse_action else None,
                                      idle_fallback=idle_fallback,preserve_source_fps=playback_preserve,
                                      reference_only=reference_only))
    fire_excluded={i for i,(action,layer,unused) in enumerate(classified)
                   if dual_to_other and action in ('fire_last','fire_last_left')
                   and i not in used and i not in ads_excluded
                   and not any(slot.semantic==action and slot.layer==layer and not slot.unused for slot in target.slots)}
    reserved={s.name.lower() for s in result}
    for i,s in enumerate(sources):
        action,layer,unused=classified[i]
        if i in used or unused or i in ads_excluded or i in fire_excluded:continue
        compatible=next((slot for slot in target.slots if slot.semantic==action
                         and slot.layer==layer and not slot.unused),None)
        alternative=(_dual_pistol_fire_alternative(s,target,action,layer)
                     if dual_to_other else None)
        if alternative:activity,compatible,layer=alternative
        # Authored alternatives keep their full motion, even when the corresponding official slot is a timer.
        fps,numframes=_timing(s,replace(compatible,hidden=False)) if compatible else (s.fps,None)
        static_notice=_static_timing_warning(s,compatible) if compatible else None
        if static_notice:warnings.append(static_notice)
        name=_reserve_sequence_name(s.name,reserved)
        if not alternative:
            activity=compatible.activity if s.activity and compatible and not _extra_activity(s.activity) else s.activity
        if melee_map is not None and not alternative and s.activity and not _extra_activity(s.activity):
            # A spared melee action is not an official target slot, so its own
            # Activity (HIT*/SWINGHARD/SECONDARYATTACK/DRAW) has no firearm layer:
            # it borrows the target playback layer name, never the timer name.
            mapped=melee_helpers.extra_activity(action,target)
            if mapped is not None:
                if (activity or '')!=mapped:
                    reason=('playback_layer' if mapped else
                            'duplicate_idle' if action=='idle' else 'no_playback_slot')
                    act_conversions.append((name,s.activity,mapped,reason))
                activity=mapped
        if _misassigned_idle_raw(s,source_profile) is not None:activity=''
        inferred=source_profile.slots[i].activity if not s.activity and i<len(source_profile.slots) else None
        result.append(PlannedSequence(name,activity,
                                     s,fps,numframes,False,None,inferred,layer))
        if not compatible and not s.loop:warnings.append(tr('额外动作 {0} 没有目标官方时间基准，保留原 FPS。', s.name))
    if keep_ads and pistol_target:
        # Only authored ADS roots donate motion, within their own Activity domain.
        # Append after every authored alternative so neither native slots nor
        # dedicated special actions are replaced by a generated fallback.
        authored=tuple(result)
        activities={row.activity.upper() for row in authored}
        donors={}
        for row in authored:
            match=re.fullmatch(r'((?:MIXED_)?ACT_(?:PRIMARY|SECONDARY|TERTIARY|FOURTH)_VM_|MIXED_ACT_VM_)'
                               r'(PRIMARYATTACK(?:_LAYER)?|SHOOT_LAYER|RELOAD)',row.activity.upper())
            if match and row.source is not None:
                domain,action=match.groups()
                donors.setdefault((domain,'reload' if action=='RELOAD' else 'fire'),row)
        for (domain,action),donor in donors.items():
            suffixes=('RELOAD_EMPTY',) if action=='reload' else ('SECONDARYATTACK','DRYFIRE','DRYFIRE_LEFT')
            for suffix in suffixes:
                activity=domain+suffix
                if activity in activities:continue
                role=_classify(replace(donor.source,name='__loka_ads_role',activity=activity),target,0)
                compatible=next((slot for slot in target.slots if
                                 (slot.semantic,slot.layer)==role[:2] and not slot.unused),None)
                if compatible is None:continue
                name=donor.name+'_'+suffix.lower();stem=name;n=1
                while name.lower() in reserved:
                    name=f'{stem}_{n}';n+=1
                reserved.add(name.lower());activities.add(activity)
                # A reload donor has already been timed for RELOAD. Re-evaluate
                # its original motion for RELOAD_EMPTY's distinct target timer.
                fps,numframes=_timing(donor.source,replace(compatible,hidden=False))
                result.append(replace(donor,name=name,activity=activity,fps=fps,numframes=numframes))
    if melee_map is not None and keep_ads:
        # Melee ADS roots carry HIT*/SHOOT/SECONDARY suffixes a firearm never uses;
        # their motion is remapped onto the firearm ADS activities.
        result=list(melee_helpers.remap_ads_rows(result,target,reserved,warnings))
    _append_unofficial_blank(result,sources,unofficial_blank,reserved)
    result,warnings=_retain_sequence_dependencies(result,sources,warnings,
                                                  excluded=ads_excluded|fire_excluded)
    preserved=tuple((row.name,row.source.name,round_fps(row.fps)) for row in result
                    if row.source is not None and row.preserve_source_fps)
    return SequencePlan(tuple(result),tuple(warnings),tuple(missing),
                        tuple(sources[i].name for i in sorted(ads_excluded)),keep_ads,
                        tuple(sources[i].name for i in sorted(fire_excluded)),
                        fps_preserved=preserved,
                        reload_substitutes=tuple(reload_substitutes),
                        reload_fallbacks=tuple(reload_fallbacks),
                        act_conversions=tuple(act_conversions))


def validate_sequence_layout(sequences, target_id: str) -> list[str]:
    slots=get_profile(target_id).slots;sequences=tuple(sequences);issues=[]
    if len(sequences)<len(slots):issues.append(tr('缺少官方 sequence 槽位'))
    for expected,actual in zip(slots,sequences):
        if expected.name!=actual.name or expected.activity!=actual.activity:
            issues.append(tr('第 {0} 个 sequence 应为 {1} / {2}', expected.index, expected.name, expected.activity))
    seen=set()
    for i,s in enumerate(sequences):
        if not math.isfinite(s.fps) or s.fps<=0:issues.append(tr('sequence FPS 无效: {0}', s.name))
        if any(c in s.name for c in '\r\n\x00"'):issues.append(tr('sequence 名称无效: {0}', repr(s.name)))
        if s.name.lower() in seen:issues.append(tr('sequence 名称重复: {0}', s.name))
        seen.add(s.name.lower())
        if i>=len(slots) and s.name.lower() in {p.name.lower() for p in slots}:
            issues.append(tr('随机动作与官方名称冲突: {0}', s.name))
    return issues
