"""Supported firearm and ordinary-melee names and native L4D2 bindings."""
from dataclasses import dataclass

from .i18n import tr, tr_noop


@dataclass(frozen=True)
class Weapon:
    id: str
    name: str
    view_models: tuple[str, ...]
    world_models: tuple[str, ...]
    category: str = 'firearm'


def _weapon(id, name, view, world):
    return Weapon(id, name, tuple('models/v_models/'+p+'.mdl' for p in view.split()),
                  tuple('models/w_models/weapons/'+p+'.mdl' for p in world.split()))


FIREARMS = (
    _weapon('pistol',tr_noop('小手枪(单持+双持)'),'v_pistola v_dual_pistola v_pistol','w_pistol_a w_pistol_b'),
    _weapon('pistol_magnum',tr_noop('马格南，沙鹰'),'v_desert_eagle','w_desert_eagle'),
    _weapon('smg',tr_noop('UZI 冲锋枪'),'v_smg','w_smg_uzi'),
    _weapon('smg_silenced',tr_noop('MAC10 消音冲锋枪'),'v_silenced_smg','w_smg_a'),
    _weapon('smg_mp5',tr_noop('MP5 冲锋枪'),'v_smg_mp5','w_smg_mp5'),
    _weapon('pumpshotgun',tr_noop('木喷，一代单喷'),'v_pumpshotgun','w_shotgun'),
    _weapon('shotgun_chrome',tr_noop('铁喷，二代单喷'),'v_shotgun_chrome','w_pumpshotgun_a'),
    _weapon('autoshotgun',tr_noop('XM1014，一代连喷'),'v_autoshotgun','w_autoshot_m4super'),
    _weapon('shotgun_spas',tr_noop('SPAS12，二代连喷'),'v_shotgun_spas','w_shotgun_spas'),
    _weapon('rifle',tr_noop('M16'),'v_rifle','w_rifle_m16a2'),
    _weapon('rifle_ak47',tr_noop('AK47'),'v_rifle_ak47','w_rifle_ak47'),
    _weapon('rifle_desert',tr_noop('SCAR，三连发'),'v_desert_rifle','w_desert_rifle'),
    _weapon('rifle_sg552',tr_noop('SG552'),'v_rif_sg552','w_rifle_sg552'),
    _weapon('hunting_rifle',tr_noop('猎枪，15连，一代连狙'),'v_huntingrifle','w_sniper_mini14'),
    _weapon('sniper_military',tr_noop('30连，二代连狙'),'v_sniper_military','w_sniper_military'),
    _weapon('sniper_awp',tr_noop('AWP'),'v_snip_awp','w_sniper_awp'),
    _weapon('sniper_scout',tr_noop('Scout'),'v_snip_scout','w_sniper_scout'),
    _weapon('rifle_m60',tr_noop('M60'),'v_m60','w_m60'),
    _weapon('grenade_launcher',tr_noop('榴弹发射器'),'v_grenade_launcher','w_grenade_launcher'),
)
MELEE_WEAPONS = tuple(Weapon(identifier,name,
    ('models/weapons/melee/v_'+model+'.mdl',),('models/weapons/melee/w_'+model+'.mdl',),'melee')
    for identifier,name,model in (
        ('baseball_bat',tr_noop('棒球棍'),'bat'),('cricket_bat',tr_noop('板球拍'),'cricket_bat'),
        ('crowbar',tr_noop('撬棍'),'crowbar'),('electric_guitar',tr_noop('电吉他'),'electric_guitar'),
        ('fireaxe',tr_noop('消防斧'),'fireaxe'),('frying_pan',tr_noop('平底锅'),'frying_pan'),
        ('golfclub',tr_noop('高尔夫球杆'),'golfclub'),('katana',tr_noop('武士刀'),'katana'),
        ('machete',tr_noop('砍刀'),'machete'),('pitchfork',tr_noop('草叉'),'pitchfork'),
        ('shovel',tr_noop('铁铲'),'shovel'),('tonfa',tr_noop('警棍'),'tonfa')))
MELEE_WEAPONS += (Weapon('knife',tr_noop('小刀'),('models/v_models/v_knife_t.mdl',),
    ('models/w_models/weapons/w_knife_t.mdl',),'melee'),)
MELEE_IDS = frozenset(w.id for w in MELEE_WEAPONS)
WEAPONS = FIREARMS + MELEE_WEAPONS
WEAPONS_BY_ID = {w.id: w for w in WEAPONS}
TARGET_WEAPONS = (_weapon('pistol_single',tr_noop('小手枪(单持)'),'v_pistola','w_pistol_a w_pistol_b'),
                  _weapon('pistol_dual',tr_noop('小手枪(双持)'),'v_dual_pistola','w_pistol_b')) + WEAPONS
TARGETS_BY_ID = {w.id:w for w in TARGET_WEAPONS}
SHOTGUN_IDS = frozenset(('pumpshotgun','shotgun_chrome','autoshotgun','shotgun_spas'))


def allowed_targets(source_id: str) -> tuple[Weapon, ...]:
    source=get_weapon(source_id)
    source_family=target_family_id(source_id)
    # Melee may convert into a firearm, but never into a shotgun: the shotgun
    # reload loop/end slots have no melee equivalent.
    melee_to_firearm=source.category=='melee'
    return tuple(w for w in TARGET_WEAPONS if target_family_id(w.id)!=source_family
                 and (w.category==source.category or (melee_to_firearm and w.category=='firearm'))
                 and (source_family in SHOTGUN_IDS or target_family_id(w.id) not in SHOTGUN_IDS))


def validate_target(source_id: str, target_id: str) -> None:
    get_weapon(target_id)
    if not any(w.id==target_id for w in allowed_targets(source_id)):
        raise ValueError(tr('目标不能与来源相同；枪械和近战分别互转；近战只能转为非霰弹枪枪械；非霰弹枪不能转为霰弹枪'))


def get_weapon(id: str) -> Weapon:
    try:
        return TARGETS_BY_ID[id]
    except KeyError as error:
        raise ValueError(tr('不支持的目标武器: {0}', id)) from error


def target_family_id(target_id: str) -> str:
    get_weapon(target_id)
    return 'pistol' if target_id in ('pistol_single','pistol_dual') else target_id


def target_profiles_for(target_id: str) -> tuple[str,...]:
    get_weapon(target_id)
    if target_id=='pistol_single':return ('pistol',)
    if target_id=='pistol_dual':return ('dual_pistol',)
    if target_id=='pistol':return ('pistol','dual_pistol')
    return (target_id,)
