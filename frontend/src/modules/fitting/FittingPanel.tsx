/**
 * CAE 카드 — **해석에 들어가는 값을 만드는 화면.**
 *
 * 여기서 나온 숫자가 솔버에 들어가고, 그 해석으로 설계가 정해진다. 그래서 이
 * 화면이 지키는 것은 하나다 — **믿을 근거를 함께 보여 준다.**
 *
 * ## 어느 식이 맞는지 화면이 고르지 않는다
 *
 * 여러 식을 같은 데이터에 맞춰 나란히 놓고 상대 RMSE 로 정렬만 한다. 적합 구간에서
 * 거의 같은 두 식이 그 밖에서는 갈린다 — Swift 는 계속 올라가고 Voce 는 포화한다.
 * 어디까지 쓸 것인지가 선택을 바꾸고, 그것은 해석하는 사람이 안다.
 *
 * ## 겹쳐 그린다
 *
 * RMSE 가 작아도 항복 근처만 크게 어긋나 있을 수 있다. 그것은 숫자로 안 보이고
 * 모양으로 보인다.
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  Blend,
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  FileDown,
  Info,
  Layers,
  MessageSquarePlus,
  Pencil,
  Plus,
  Trash2,
  X,
} from 'lucide-react'

import { DeclaredCardDialog } from '@/modules/fitting/DeclaredCardDialog'
import { GroupsPanel } from '@/modules/materials/GroupsPanel'
import { groupsApi } from '@/modules/materials/api.groups'
import { InheritedFields, densityToSi } from '@/modules/fitting/InheritedFields'
import { DeckReadinessCheck } from '@/modules/fitting/DeckReadinessTable'
import { ExportMenu } from '@/modules/fitting/ExportMenu'
import { STATUS_LABELS, fittingApi } from '@/modules/fitting/api'
import { RunPicker } from '@/modules/fitting/RunPicker'
import type { RunChoice } from '@/modules/fitting/RunPicker'
import { CurveBasisPicker } from '@/modules/fitting/CurveBasisPicker'
import { basisReady, basisRequest, basisSuffix } from '@/modules/fitting/curveBasis'
import type { CurveBasis } from '@/modules/fitting/curveBasis'
import type {
  Fit,
  FitPreview,
  InheritedValue,
  PropertyCard,
} from '@/modules/fitting/api'
import { statisticsApi } from '@/modules/statistics/api'
import type { StatisticsGroup } from '@/modules/statistics/api'
import {
  groupKey,
  hasTemperatureSiblings,
  sameGroup,
  temperatureSuffix,
  temperatureText,
} from '@/modules/statistics/temperature'
import { CurveChart } from '@/modules/tests/CurveChart'
import { ApiError } from '@/shared/api/client'
import { CreatedOn } from '@/shared/components/CreatedOn'
import { WarningList } from '@/shared/components/WarningList'
import { ErrorNotice } from '@/shared/components/ErrorNotice'
import { Badge } from '@/shared/components/ui/badge'
import { AskDialog, askedMessage } from '@/shared/components/AskDialog'
import { ConfirmDialog } from '@/shared/components/ConfirmDialog'
import { Button } from '@/shared/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/shared/components/ui/dialog'
import { Input } from '@/shared/components/ui/input'
import { Label } from '@/shared/components/ui/label'
import { BlockChips, CardBlocks } from '@/modules/fitting/CardBlocks'
import { AskedBadge, COMMENT, RemarkBadge } from '@/modules/fitting/CardRemarks'
import { RemarkDialog } from '@/modules/fitting/RemarkDialog'
import { CodeChip } from '@/shared/components/CodeChip'
import { cardKind, kindLabel } from '@/modules/fitting/cardKind'
import { LveCardDialog } from '@/modules/fitting/LveCardDialog'
import { hasLve } from '@/modules/fitting/lve'
import { useResource } from '@/shared/hooks/useResource'
import { canEdit, lockedTitle } from '@/modules/ownership/access'
import { useAuth } from '@/shared/auth/AuthContext'
import { isDataSteward } from '@/shared/auth/roles'
import { axisLabel, formatScalar, toDisplay } from '@/shared/units'

/** 이 이상 어긋나면 눈에 띄게 한다. 커널이 같은 값에서 경고를 단다. */
const NOTABLE_RMSE = 0.05

interface Props {
  materialId: string
  /** 묶음 결과를 만들거나 지웠다 — 재료 화면의 물성 표가 다시 읽는다(2026-11-28). */
  onGroupsChanged?: () => void
}

interface GroupKey {
  test_type_key: string
  test_type_label: string
  /** 경화식·초탄성·유변 식에 넣을 수 있나 — 서버가 채택 결과의 열로 판단한다. */
  fittable: boolean
  /** 이 묶음의 곡선에 맞출 수 있는 식이 담기는 블록 — 단추 이름의 근거. */
  fit_blocks: string[]
  orientation: string
  /** 묶음의 시험 온도(K, `null` 은 미기재) — 묶음은 종류 · 방향 · 온도다(2026-11-15). 요청에 싣는다. */
  temperature_k: number | null
  sample_count: number
}

/** 밀도를 보여 줄 기호. **표가 정한다** — 손으로 적으면 표만 바뀌었을 때 어긋난다. */

/**
 * 몇 번째 일인가. **차례가 화면에 없으면 사람은 위에서부터 누른다** — 실제로
 * 「쓸 시험」 을 고른 뒤 바로 위의 「적어 둔 값으로」 를 눌렀다.
 */
function Step({
  n,
  label,
  hint,
  className,
}: {
  n: number
  label: string
  hint?: string
  className?: string
}) {
  return (
    <span className={`flex items-center gap-1.5 ${className ?? ''}`} title={hint}>
      <span className="bg-muted text-muted-foreground flex size-5 items-center justify-center rounded-full text-[11px] tabular-nums">
        {n}
      </span>
      <span className="text-sm font-medium">{label}</span>
    </span>
  )
}

/** 「정보」 가 보이는 표. 단추가 하나 늘면 여기도 한 줄 — 단추와 표가 갈리면 표가 거짓말한다. */
const CARD_KINDS: { name: string; input: string; output: string; deck: string }[] = [
  {
    name: '재료 기본 정보 카드',
    input: '재료에 적어 둔 값(문헌·규격·밀시트) + 밀도·푸아송비. 시험이 없어도 됩니다.',
    output: '탄성 · 열물성 블록 + 「함께 실을 항목란」 에서 고른 블록(전기 · 광학 · 흡습 등) · 참고 물성',
    deck: '*ELASTIC · *EXPANSION 등',
  },
  {
    name: '탄소성 카드',
    input: '인장 채택 곡선들의 대표 곡선(진소성변형률–진응력)',
    output: '탄성계수 + 경화식 계수(Voce·Swift…) + 소성 표',
    deck: '*ELASTIC + *PLASTIC',
  },
  {
    name: '초탄성 카드',
    input: '고무 인장의 채택 곡선 — 공칭 응력·공칭 변형률',
    output: 'Neo-Hookean·Mooney-Rivlin·Yeoh·Ogden 계수 + 초기 전단탄성률',
    deck: '*HYPERELASTIC',
  },
  {
    name: '유변 카드',
    input: '레오미터 유동 스윕의 채택 곡선 — 전단율·점도',
    output: 'Cross·Carreau 계수 + 영전단 점도',
    deck: '*VISCOSITY',
  },
  {
    name: '선형탄성구간(LVE) 카드',
    input: 'DMA 변형률 스윕의 선형 구간',
    output: '저장 탄성률 E′ + 선형 한계 변형률 (+ 켜면 열물성)',
    deck: '*ELASTIC',
  },
  {
    name: '점탄성 카드',
    input:
      'DMA 마스터커브의 Prony 적합(시편 하나 또는 글로벌 피팅 묶음) · 응력완화의 시간 영역 Prony 묶음',
    output: 'Prony 계수 한 벌 + 순간 탄성률 + 온도 이동(WLF · Arrhenius, 있으면)',
    deck: '*ELASTIC + *VISCOELASTIC',
  },
  {
    name: '속도 의존 카드',
    input: '변형률 속도가 다른 인장 시험들의 글로벌 피팅 묶음',
    output: '기준 속도 소성 표 + 속도별 소성 표 (+ Cowper-Symonds·Johnson-Cook)',
    deck: '*PLASTIC, RATE=…',
  },
]

/**
 * 글로벌 피팅 방법 → 단추 이름. 방법의 이름(「Prony 글로벌 피팅」)은 계산의 이름이라
 * 단추에 그대로 쓰면 다른 단추(재료 기본 정보 카드·탄소성 카드)와 층이 안 맞는다.
 * 모르는 방법은 `<방법 이름> 카드` 로 선다 — 새 방법이 붙어도 단추는 선다.
 */
const GROUP_CARD_LABELS: Record<string, string> = {
  'viscoelastic.prony_group': '점탄성 카드',
  'tensile.rate_family': '속도 의존 카드',
  'flexural.equivalent': '굽힘 등가 E 카드',
}

export function FittingPanel({ materialId, onGroupsChanged }: Props) {
  const stats = useResource(() => statisticsApi.forMaterial(materialId), [materialId])
  // **재료 상세는 그 재료의 카드만 본다.** 쪽으로 오지만 한 재료의 카드가
  // 상한을 넘는 일은 없다 — 넘으면 그것 자체가 알아야 할 일이다.
  const cards = useResource(() => fittingApi.cards({ material_id: materialId }), [materialId])
  const cardRows = cards.data?.items ?? []
  const [group, setGroup] = useState<GroupKey | null>(null)
  const [preview, setPreview] = useState<FitPreview | null>(null)
  const [chosen, setChosen] = useState<string | null>(null)
  /**
   * 이 카드에 쓸 시험. **`null` 이면 채택된 전부** — 「고르지 않았다」와
   * 「전부 골랐다」를 같게 둔다. 그래야 요청에 목록이 안 실리고, 안 골랐다는
   * 사실이 카드 근거에도 그대로 남는다.
   */
  const [usedRuns, setUsedRuns] = useState<string[] | null>(null)
  /**
   * 대표 곡선을 무엇으로 — 평균 · 중앙값 · 하한 · 상한(2026-09-29). 전에는 늘 평균이었다.
   * 통계 화면이 「어느 것을 쓸지는 피팅할 때 고르면 된다」 고 적어 두고도 고를 자리가 없었다.
   */
  const [basis, setBasis] = useState<CurveBasis>({ kind: 'mean' })
  // **눈으로 보고 정하는 값들이다.** 저장 모달에 있었더니 숫자를 타이핑하고
  // 저장 버튼을 누른 뒤에야 결과를 봤다 — 194 MPa 가 갈리는 결정을 눈 감고
  // 내리는 셈이었다. 여기로 올려 그래프와 함께 움직이게 한다.
  const [extrapolate, setExtrapolate] = useState('')
  const [blendWith, setBlendWith] = useState('')
  const [blendWeight, setBlendWeight] = useState(0.5)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<Error | null>(null)
  const [saving, setSaving] = useState(false)
  const [declaring, setDeclaring] = useState(false)
  // 적합 카드 모달. 「탄소성 카드」「초탄성 카드」「유변 카드」 단추가 연다 — 어느 단추로
  // 열었는지(`fitBlock`)가 곧 어느 식을 견줄지다.
  const [fitting, setFitting] = useState(false)
  const [fitBlock, setFitBlock] = useState<string | null>(null)
  const blockSpecs = useResource(() => fittingApi.blocks(), [])
  const familyList = useResource(() => fittingApi.families(), [])
  /** 이 블록에 담기는 식들 — 미리보기에 그것만 견주게 보낸다. 목록이 아직이면 빈 것(전부). */
  const familiesOf = (block: string | null) =>
    block ? (familyList.data ?? []).filter((one) => one.block === block).map((one) => one.key) : []
  const fitKind = fitBlock ? kindLabel(fitBlock, blockSpecs.data ?? []) : '탄소성'
  /** 식을 부르는 말 — 탄소성은 「경화식」 이 이름이고, 나머지는 「<종류> 식」 이다. */
  const fitFamilyWord = fitBlock && fitBlock !== 'hardening' ? `${fitKind} 식` : '경화식'

  const groups: GroupKey[] = (stats.data?.groups ?? [])
    // **채택된 것이 있으면 적합할 수 있다.** 1건이면 그 곡선이 곧 입력이다 —
    // 평균 낼 상대가 없다는 것과 그릴 곡선이 없다는 것은 다르다.
    //
    // 여기 2건 문턱이 남아 있어서, 물성 탭에는 곡선이 뜨는데 이 탭에서는
    // "적합할 대표 곡선이 없습니다" 가 떴다. 서버는 이미 1건을 받는다.
    // 여러 개가 낫다는 것은 막을 이유가 아니라 **적을 이유**다 — 1건으로 만든
    // 카드에는 그 사실이 근거와 솔버 덱 머리글에 남는다.
    .filter((item) => item.sample_count >= 1)
    .map((item) => ({
      test_type_key: item.test_type_key,
      test_type_label: item.test_type_label,
      orientation: item.orientation,
      temperature_k: item.temperature_k ?? null,
      sample_count: item.sample_count,
      // 옛 응답(칸이 없음)은 된다고 본다 — 서버가 늘 보내므로 실제로는 안 걸린다.
      fittable: item.fittable ?? true,
      // 옛 응답이면 경화식 하나 — 그것이 이 단추의 원래 뜻이었다.
      fit_blocks: item.fit_blocks ?? (item.fittable ?? true ? ['hardening'] : []),
    }))
  // **경화식·초탄성 길은 적합할 곡선이 있는 묶음에만 연다.** DMA 묶음에 「경화식
  // 맞춰 보기」 가 떠서 누르면 422 였다(2026-09-05 실사용).
  const fittableGroups = groups.filter((item) => item.fittable)
  /** 「탄소성 카드 · MD」 처럼 블록마다 묶음마다 하나. 같은 블록의 묶음이 하나뿐이면 방향은 뺀다. */
  const fitButtons = fittableGroups.flatMap((item) =>
    item.fit_blocks.map((block) => ({ item, block }))
  )
  /**
   * 단추 꼬리 — 같은 블록의 단추가 여럿일 때 **무엇이 갈리는지만** 붙인다. 방향이 갈리면 방향,
   * 같은 종류 · 방향에 온도 묶음이 둘 이상이면 온도(2026-11-15). 하나뿐이면 전과 같다.
   */
  const fitSuffix = (item: GroupKey, block: string) => {
    const same = fitButtons.filter((one) => one.block === block).map((one) => one.item)
    const orientations = new Set(same.map((one) => one.orientation))
    const parts = [
      orientations.size > 1 ? item.orientation : null,
      hasTemperatureSiblings(item, same) ? temperatureText(item.temperature_k) : null,
    ].filter(Boolean)
    return parts.length > 0 ? ` · ${parts.join(' · ')}` : ''
  }
  // 선형탄성구간(LVE) 길 — 선형 한계 변형률을 낸 DMA 묶음.
  const lveGroups = (stats.data?.groups ?? []).filter(
    (item) => item.sample_count >= 1 && hasLve(item)
  )
  const [lveFor, setLveFor] = useState<StatisticsGroup | null>(null)
  // **글로벌 피팅도 단추 하나다**(2026-09-05). 절로 펼쳐 두면 탭이 「단추 줄 + 카드 목록」
  // 이라는 한 층이 못 된다. 방법마다 단추 하나 — 점탄성(Prony 묶음)·속도 의존(속도별
  // 묶음) — 이고, 그 재료에 그 방법이 붙는 시험종류가 있을 때만 선다. 단추 안 모달에
  // 글로벌 피팅과 그 결과, 결과마다 카드 만들기가 있다.
  const groupKinds = useResource(() => groupsApi.kinds(), [])
  const testTypeKeys = new Set((stats.data?.groups ?? []).map((item) => item.test_type_key))
  // **시험 종류를 여럿 함께 받는 묶음은 그 종류가 다 있을 때만**(2026-11-15). 응력완화 + DMA
  // 를 잇는 묶음이 DMA 만 있는 재료에도 서서, 눌러도 응력완화 후보가 없는 창이 열렸다.
  const groupWays = (groupKinds.data ?? [])
    .map((spec) => ({
      spec,
      appliesTo: spec.applies_to.find((key) => testTypeKeys.has(key)) ?? null,
    }))
    .filter(
      (one) =>
        one.appliesTo !== null &&
        Object.keys(one.spec.needs_by_type ?? {}).every((key) => testTypeKeys.has(key))
    )
  const [groupsFor, setGroupsFor] = useState<(typeof groupWays)[number] | null>(null)
  const [showingKinds, setShowingKinds] = useState(false)

  // 재료가 바뀌면 고른 묶음을 버린다. 라우트 파라미터만 바뀌면 이 컴포넌트는
  // 다시 마운트되지 않아, 남겨 두면 **다른 재료의 묶음을 적합하려 든다.**
  useEffect(() => {
    setGroup(null)
    setPreview(null)
    setChosen(null)
    setUsedRuns(null)
  }, [materialId])

  // **묶음이 바뀌면 고른 시험도 버린다.** 남겨 두면 다른 묶음의 id 를 보내게
  // 되고, 서버가 「이 묶음에 채택돼 있지 않다」 로 막는다 — 사람은 왜 막혔는지
  // 알 수 없다.
  /**
   * **가장 마지막에 보낸 요청의 답만 받는다**(2026-11-15 전반 점검). MD 로 「맞춰 보기」 를 누르고
   * 답이 오기 전에 TD 를 누르면 TD 가 켜진 채 MD 의 그림이 섰고 「생성」 은 TD 로 나갔다. 설정을
   * 연달아 바꿀 때도 재요청 둘의 답이 뒤집혀 오면 옛 설정의 그림이 남았다.
   */
  const asked = useRef(0)
  useEffect(() => {
    setUsedRuns(null)
    asked.current += 1
  }, [group?.test_type_key, group?.orientation, group?.temperature_k, materialId])

  useEffect(() => {
    if (!group && fittableGroups.length > 0) setGroup(fittableGroups[0])
  }, [group, fittableGroups])

  async function run(target: GroupKey, keep = false) {
    const mine = ++asked.current
    setBusy(true)
    setError(null)
    if (!keep) {
      setPreview(null)
      setChosen(null)
    }
    try {
      const result = await fittingApi.preview({
        material_id: materialId,
        test_type_key: target.test_type_key,
        orientation: target.orientation,
        // **어느 온도 묶음인가**(2026-11-15). `null` 은 미기재 묶음 — 서버가 그대로 고른다.
        temperature_k: target.temperature_k,
        // 연 단추의 블록에 담기는 식만 — 비우면 이 묶음의 열에 맞는 식 전부를 견준다.
        families: familiesOf(fitBlock),
        // **저장하고 나서야 알면 늦다.** 뺀 것과 안 뺀 것의 적합이 어떻게
        // 다른지 눈으로 보고 정해야 한다.
        test_run_ids: usedRuns,
        // 평균이면 안 싣는다 — 서버 기본이 평균이다.
        basis: basisRequest(basis),
        extrapolate_to: extrapolate === '' ? null : Number(extrapolate),
        // 셋을 함께 줘야 혼합 곡선이 후보에 하나 더 붙는다.
        blend_primary: blendWith && chosen ? chosen : null,
        blend_with: blendWith || null,
        blend_weight: blendWith ? blendWeight : null,
      })
      if (mine !== asked.current) return // 그 사이 묶음 · 설정이 바뀌었다 — 옛 답이다
      setPreview(result)
      if (!keep) {
        // 가장 잘 맞는 것을 **미리 켜 두기만** 한다. 고른 것은 아니다 — 바꿀 수
        // 있고, 바꾸는 것이 이 화면의 목적이다.
        setChosen(result.fits[0]?.family ?? null)
      }
    } catch (caught) {
      if (mine === asked.current)
        setError(caught instanceof Error ? caught : new Error('적합에 실패했습니다.'))
    } finally {
      if (mine === asked.current) setBusy(false)
    }
  }

  /**
   * 주식을 고른다. **혼합은 고르는 대상이 아니다.**
   *
   * 혼합 후보는 서버가 `voce+swift` 처럼 `+` 가 든 키로 돌려주는데, 그것을 주식으로
   * 삼아 다시 물으면 서버가 혼합을 조용히 빼고 답한다 — 그러면 그래프와 선택이
   * 함께 사라진다(2026-09-11 VOC). 혼합은 「주식 + 상대 + 비중」 이라는 상태이지
   * 후보가 아니다. 상대를 주식으로 고르거나 식을 안 쓰기로 하면 상대는 푼다.
   */
  function choose(family: string | null) {
    if (family?.includes('+')) return
    if (family === null || family === blendWith) setBlendWith('')
    setChosen(family)
  }

  // **조정하면 다시 그린다.** 계산은 서버가 한다 — 화면이 식을 복제하면 두
  // 곳이 갈리고, 그때 그래프가 카드와 다른 곡선을 보여 준다.
  useEffect(() => {
    // 상·하한은 방법까지 골라야 선다 — 고르는 중에는 옛 그림을 둔다(머리에 무엇의 그림인지 적혀 있다).
    if (!group || !preview || !basisReady(basis)) return
    const timer = setTimeout(() => void run(group, true), 350)
    return () => clearTimeout(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [extrapolate, blendWith, blendWeight, chosen, usedRuns, basis])

  /**
   * 고른 묶음의 시험들. **이상치 후보에 표를 달아 둔다** — 통계 화면과 같은
   * 규칙으로, 표시만 하고 버리지는 않는다.
   *
   * 미리보기가 찾은 **구간이 유난히 짧은 시편**도 같은 표다(2026-09-18). 구간이
   * 다른 시편들은 서버가 공통 구간으로 맞춰 주는데, 일찍 끊어진 하나가 그 끝을
   * 정하면 나머지의 뒤쪽이 통째로 잘린다 — 빼는 것은 여기서 사람이 정한다.
   */
  const runChoices: RunChoice[] = useMemo(() => {
    const found = (stats.data?.groups ?? []).find((item) => sameGroup(item, group))
    if (!found) return []
    const flagged = new Map<string, string[]>()
    for (const scalar of found.scalars ?? []) {
      for (const outlier of scalar.outliers ?? []) {
        const at = String(outlier.test_run_id)
        flagged.set(at, [...(flagged.get(at) ?? []), scalar.label])
      }
    }
    for (const short of preview?.short_runs ?? []) {
      const at = String(short.test_run_id)
      flagged.set(at, [...(flagged.get(at) ?? []), '구간 짧음'])
    }
    return (found.test_run_ids ?? []).map((id, at) => ({
      id: String(id),
      name: found.record_names?.[at] ?? String(id),
      flags: flagged.get(String(id)) ?? [],
    }))
  }, [stats.data, group, preview?.short_runs])

  // 묶음도 없고 카드도 없다 — 무엇을 하라고 할지가 갈리는 자리다.
  const nothing = !stats.loading && groups.length === 0 && cardRows.length === 0

  return (
    <section>
      {/* 적합 오류는 모달이 연 동안 모달 안에만 — 두 곳에 같은 상자가 뜬다. */}
      <ErrorNotice error={stats.error ?? cards.error ?? (fitting ? null : error)} className="mb-4" />
      {/* **만들기가 위, 목록이 아래**(2026-09-05). 목록을 먼저 뒀더니 카드가 몇 장
          쌓인 뒤로는 만드는 자리가 화면 아래로 밀려 「어디서 만드나」 가 됐다.
          머리는 늘 선다 — 시험이 없어도 적어 둔 값으로 만드는 길은 있다. */}
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <h3 className="font-medium">새 카드 생성</h3>
        {/* **재료 기본 정보가 맨 앞이다.** 시험이 없어도 열리는 길이고, 다른 카드가 이것을 함께 싣기도 한다(2026-09-05). 「적어 둔 값으로」 라는 이름으로
            따로 아래 두었더니 만드는 자리가 둘로 읽혔다(2026-09-05). 시험에서 나온
            값이 하나도 안 들어간다는 것은 대화상자가 말한다. */}
        <Button
          size="sm"
          variant="outline"
          onClick={() => setDeclaring(true)}
          title="시험 없이, 재료에 적어 둔 값(문헌·규격·밀시트)과 밀도·푸아송비만으로 카드를 만듭니다."
        >
          <BookOpen className="size-3.5" />
          재료 기본 정보 카드
        </Button>
        {/* **시험 종류에 맞는 길만 보인다.** 경화식·초탄성은 응력–변형률 곡선, LVE 는
            변형률 스윕, 점탄성은 마스터커브에서 온다 — 없는 길을 보여 주면 눌러 보고
            422 로 배운다. */}
        {/* **나오는 물성의 이름으로 선다.** 「적합 카드」 처럼 중립인 이름은 무엇이 나오는지
            말해 주지 않아 탄소성을 찾던 사람도 헤맨다(2026-09-13). 어느 블록의 단추가 서는지는
            서버가 묶음의 열과 등록된 식의 축으로 정한다(`fit_blocks`) — 확장이 유변 식을
            더하면 「유변 카드」 가 저절로 선다. */}
        {fitButtons.map(({ item, block }) => {
          const label = kindLabel(block, blockSpecs.data ?? [])
          return (
            <Button
              key={`${block}-${groupKey(item)}`}
              size="sm"
              variant="outline"
              onClick={() => {
                setGroup(item)
                setFitBlock(block)
                setPreview(null)
                setChosen(null)
                // **앞 카드의 조정값을 물려받지 않는다**(2026-11-15 전반 점검) — 탄소성에서 정한
                // 늘릴 한계 · 혼합 상대가 다른 블록 · 다른 방향의 맞춰 보기에 그대로 실렸다.
                setExtrapolate('')
                setBlendWith('')
                setBlendWeight(0.5)
                setBusy(false)
                setError(null)
                setFitting(true)
              }}
              title={`${item.test_type_label} 채택 곡선의 대표 곡선에 ${label} 식을 맞춰 카드로 만듭니다.`}
            >
              <FileDown className="size-3.5" />
              {label} 카드
              {fitSuffix(item, block)}
            </Button>
          )
        })}
        {lveGroups.map((item) => (
          <Button
            key={groupKey(item)}
            size="sm"
            variant="outline"
            onClick={() => setLveFor(item)}
            title="변형률 스윕의 선형 구간 저장 탄성률과 한계 변형률을 카드로 만듭니다."
          >
            <FileDown className="size-3.5" />
            선형탄성구간(LVE) 카드 · {item.orientation}
            {hasTemperatureSiblings(item, lveGroups) && ` · ${temperatureText(item.temperature_k)}`}
          </Button>
        ))}
        {groupWays.map((way) => (
          <Button
            key={way.spec.id}
            size="sm"
            variant="outline"
            onClick={() => setGroupsFor(way)}
            title={`${way.spec.label} — 시편 여럿의 결과를 하나로 묶고(글로벌 피팅), 그 묶음으로 카드를 만듭니다.`}
          >
            <Layers className="size-3.5" />
            {GROUP_CARD_LABELS[way.spec.id] ?? `${way.spec.label} 카드`}
          </Button>
        ))}
        {/* **어느 단추가 무엇을 만드는지.** 다섯 종류가 한 줄에 서면 이름만으로는 입력과
            결과가 안 읽힌다 — 표 하나로 답한다(2026-09-05). */}
        <Button
          size="sm"
          variant="ghost"
          className="ml-auto"
          aria-label="카드 종류 설명"
          title="어느 단추가 무엇으로 무엇을 만드는지"
          onClick={() => setShowingKinds(true)}
        >
          <Info className="size-4" />
          정보
        </Button>
        {/* 「이 재료로 어느 솔버 형식이 나오나」 — 전에는 탭 아래에 표가 늘 펼쳐져 있었다.
            형식이 50개가 넘자 누를 것 없는 긴 표가 됐다 — 점검용이라 모달로 연다(2026-09-29). */}
        <DeckReadinessCheck materialId={materialId} className="ml-auto" />
      </div>
      <Dialog open={showingKinds} onOpenChange={(next) => !next && setShowingKinds(false)}>
        <DialogContent className="sm:max-w-3xl">
          <DialogHeader>
            <DialogTitle>카드 종류</DialogTitle>
            <DialogDescription>
              위 단추 하나가 카드 한 종류입니다. 그 재료에 입력이 있는 단추만 섭니다.
            </DialogDescription>
          </DialogHeader>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-muted-foreground border-b text-left text-xs">
                  <th className="py-1.5 pr-3 font-medium">카드</th>
                  <th className="py-1.5 pr-3 font-medium">입력</th>
                  <th className="py-1.5 pr-3 font-medium">나오는 것</th>
                  <th className="py-1.5 font-medium">덱</th>
                </tr>
              </thead>
              <tbody className="align-top">
                {CARD_KINDS.map((one) => (
                  <tr key={one.name} className="border-b last:border-0">
                    <td className="py-2 pr-3 font-medium whitespace-nowrap">{one.name}</td>
                    <td className="text-muted-foreground py-2 pr-3">{one.input}</td>
                    <td className="py-2 pr-3">{one.output}</td>
                    <td className="text-muted-foreground py-2 font-mono text-xs whitespace-nowrap">
                      {one.deck}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="text-muted-foreground text-xs">
            「경화식 맞춰 보기」 는 탄소성 식만, 「초탄성 카드」 · 「유변 카드」 는 각자의 식만
            견줍니다. 점탄성 · 속도 의존 · 크리프 식 · S-N · 이방성 · 온도별 소성은 먼저 글로벌
            피팅으로 시편들을 하나로 묶고, 그 묶음을 카드로 만듭니다.
          </p>
        </DialogContent>
      </Dialog>
      {groupsFor && (
        <Dialog open onOpenChange={(next) => !next && setGroupsFor(null)}>
          <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-4xl">
            <DialogHeader>
              <DialogTitle>
                {GROUP_CARD_LABELS[groupsFor.spec.id] ?? `${groupsFor.spec.label} 카드`}
              </DialogTitle>
              <DialogDescription>
                시편 여럿의 결과를 하나로 묶는 <b>글로벌 피팅</b>과 그 결과입니다. 결과마다
                「카드」 단추가 그 묶음을 카드로 만듭니다. 묶음 결과는 물성 탭의 표에도
                [피팅] 으로 섭니다.
              </DialogDescription>
            </DialogHeader>
            <GroupsPanel
              materialId={materialId}
              appliesTo={groupsFor.appliesTo ?? undefined}
              only={groupsFor.spec.id}
              onCardMade={() => {
                setGroupsFor(null)
                void cards.reload()
              }}
              onGroupsChanged={onGroupsChanged}
            />
          </DialogContent>
        </Dialog>
      )}

      {/* **카드가 있으면 이 말은 거짓이다.** 점탄성 카드는 통계 묶음 없이
          만들어진다(Prony 는 시험 1건에 매달린다) — 전에는 묶음이 없으면 카드도
          있을 수 없어서 같은 조건이었는데, 이제 갈린다.

          이때는 아래 목록을 아예 안 그린다. 빈 상자 둘이 겹쳐 뜨면 무엇을
          하라는 말인지가 흐려진다. */}
      {nothing && (
        <div className="text-muted-foreground rounded-md border py-12 text-center text-sm">
          적합할 곡선이 없습니다. 시험 상세의 <b>처리</b> 탭에서 돌려 보고 저장한 뒤{' '}
          <b>채택</b>하면, 그 곡선이 여기의 입력이 됩니다.
          <br />
          점탄성 카드는 시험 상세의 <b>점탄성</b> 탭에서 Prony 를 맞춘 뒤 만듭니다.
        </div>
      )}

      {/* **경화식은 모달에서 만든다**(2026-09-05). 1~3단계와 그래프가 탭 본문에 늘
          펼쳐져 있어서, 카드 목록이 그 아래로 밀리고 「이 탭이 뭘 하는 자리인가」 가
          흐려졌다. 재료 기본 정보·선형탄성구간과 같은 모양 — 위의 단추가 열고, 만들면
          닫힌다. */}
      {fitting && (
        <Dialog open onOpenChange={(next) => !next && setFitting(false)}>
          <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-5xl">
            <DialogHeader>
              <DialogTitle>{fitKind} 카드 생성</DialogTitle>
              <DialogDescription>
                채택된 곡선으로 만든 대표 곡선(평균·중앙값·하한·상한)에 {fitFamilyWord} 여럿을 맞춰 나란히 놓고, 하나를
                골라 식 계수{fitBlock === 'hardening' && '와 소성 표'}를 카드로 만듭니다. 「생성」
                전까지는 아무것도 저장되지 않습니다.
              </DialogDescription>
            </DialogHeader>
            <ErrorNotice error={error} />
            <div className="space-y-3">
            {fittableGroups.length > 0 && (
              <div className="mb-1 flex flex-wrap items-center gap-2">
                {/* **「묶음」만으로는 무엇을 고르는지 알 수 없다.** 재료의 어느
                    시험·어느 방향을 볼지 고르는 자리이고, 그 안의 채택된 곡선들이
                    평균 나서 대표 곡선이 된다. */}
                <Step n={1} label="무엇으로" hint="시험 종류 · 방향으로 묶습니다. n 은 평균 낸 시편 수입니다." />
                {fittableGroups
                  .filter((item) => !fitBlock || item.fit_blocks.includes(fitBlock))
                  .map((item) => {
                  const key = groupKey(item)
                  const active = sameGroup(group, item)
                  return (
                    <Button
                      key={key}
                      size="sm"
                      variant={active ? 'default' : 'outline'}
                      onClick={() => {
                        setGroup(item)
                        setPreview(null)
                        setChosen(null)
                      }}
                    >
                      {item.test_type_label} · {item.orientation}
                      {hasTemperatureSiblings(item, fittableGroups) &&
                        ` · ${temperatureText(item.temperature_k)}`}
                      <span className="opacity-70">n={item.sample_count}</span>
                    </Button>
                  )
                })}
              </div>
            )}

            {/* **차례가 일의 차례와 같아야 한다.** 전에는 「맞춰 보기」 단추가 쓸
                시험을 고르는 자리보다 위에 있었다 — 고르기 전에 누르라고 놓인 셈이다.
                그리고 시험과 상관없는 「적어 둔 값으로」 가 맨 위에 있어서 그것이
                1단계처럼 읽혔다. */}
            {fittableGroups.length > 0 && runChoices.length > 1 && (
              <div className="mt-3">
                <Step n={2} label="어느 시험으로" className="mb-1" />
                <RunPicker runs={runChoices} used={usedRuns} onChange={setUsedRuns} />
              </div>
            )}

            {/* **대표 곡선을 무엇으로**(2026-09-29). 평균만 있던 자리에 중앙값·하한·상한을 둔다 —
                강도 평가는 하한, 충돌 에너지·성형 하중은 상한 곡선으로 한 번 더 돌린다. */}
            {fittableGroups.length > 0 && (
              <div className="mt-3">
                <Step n={3} label="대표 곡선" className="mb-1" />
                <CurveBasisPicker
                  value={basis}
                  onChange={setBasis}
                  samples={usedRuns?.length ?? group?.sample_count ?? 0}
                />
              </div>
            )}

            {fittableGroups.length > 0 && (
              <div className="mt-3 mb-4">
                <div className="mb-1 flex flex-wrap items-center gap-2">
                  <Step n={4} label="어느 식에 맞출까" />
                  <Button
                    size="sm"
                    variant="secondary"
                    className="ml-auto"
                    disabled={!group || busy || !basisReady(basis)}
                    onClick={() => group && run(group)}
                  >
                    {/* '적합해 보기' 는 "적합해 보인다"(suitable) 로 읽힌다. '견주기'
                        는 무엇과 무엇을 견주는지가 안 보였다 — 이 버튼이 하는 일은
                        **여러 경화식을 같은 곡선에 맞춰 나란히 놓고, 시험 구간 밖을
                        얼마나 늘릴지 정하게 하는 것**이다. 저장은 아직 아니다. */}
                    {busy ? '맞춰 보는 중…' : `${fitFamilyWord} 맞춰 보기`}
                  </Button>
                </div>
                {/* **한 줄로 무엇을 하는 자리인지 말한다.** 단추 이름만으로는 담기지
                    않는다 — 맞추는 것과 늘리는 것이 한 화면에서 일어난다. */}
                <p className="text-muted-foreground text-xs">
                  여러 <b>경화식</b>(Voce · Swift · Hockett-Sherby …)을 같은 곡선에 맞춰{' '}
                  <b>나란히 놓습니다.</b> 측정 구간에서는 거의 겹치는 식들이 그 밖에서 크게
                  갈리므로, <b>해석에 필요한 변형률까지 얼마나 늘릴지</b>를 그림을 보고
                  정합니다. 누른다고 저장되지 않습니다.
                </p>
              </div>
            )}

            {preview && (
              <FitComparison
                extrapolate={extrapolate}
                onExtrapolate={setExtrapolate}
                blendWith={blendWith}
                onBlendWith={setBlendWith}
                blendWeight={blendWeight}
                onBlendWeight={setBlendWeight}
                preview={preview}
                chosen={chosen}
                onChoose={choose}
                onSave={() => setSaving(true)}
              />
            )}
            </div>
          </DialogContent>
        </Dialog>
      )}

      {/* 만든 카드. 없을 때는 위의 빈 안내가 이미 말했으므로 상자를 안 그린다. */}
      {!nothing && (
        <div className="mt-6 border-t pt-4">
          <CardList
            cards={cardRows}
            loading={cards.loading}
            onChanged={() => cards.reload()}
            onError={setError}
          />
        </div>
      )}


      {lveFor && (
        <LveCardDialog
          materialId={materialId}
          group={lveFor}
          onClose={() => setLveFor(null)}
          onDone={() => {
            setLveFor(null)
            void cards.reload()
          }}
        />
      )}

      <DeclaredCardDialog
        materialId={materialId}
        open={declaring}
        onClose={() => setDeclaring(false)}
        onSaved={() => void cards.reload()}
      />


      {group && (
        <SaveDialog
          candidates={preview?.fits ?? []}
          extrapolate={extrapolate}
          blendWith={blendWith}
          blendWeight={blendWeight}
          open={saving}
          materialId={materialId}
          group={group}
          family={chosen}
          block={fitBlock ?? 'hardening'}
          testRunIds={usedRuns}
          basis={basisRequest(basis)}
          basisLabel={preview?.basis_label ?? '평균'}
          elastic={preview?.elastic ?? []}
          onClose={() => setSaving(false)}
          onSaved={() => {
            setSaving(false)
            setFitting(false)
            cards.reload()
          }}
        />
      )}
    </section>
  )
}

function FitComparison({
  preview,
  chosen,
  onChoose,
  onSave,
  extrapolate,
  onExtrapolate,
  blendWith,
  onBlendWith,
  blendWeight,
  onBlendWeight,
}: {
  preview: FitPreview
  chosen: string | null
  onChoose: (family: string | null) => void
  onSave: () => void
  /** 여기까지 늘려 **그린다.** 저장은 아직 아니다. */
  extrapolate: string
  onExtrapolate: (value: string) => void
  blendWith: string
  onBlendWith: (value: string) => void
  blendWeight: number
  onBlendWeight: (value: number) => void
}) {
  // **`chosen === null` 은 '아직 안 골랐다' 가 아니라 '식을 안 쓴다' 다.**
  // 전에는 여기서 `?? preview.fits[0]` 로 되돌려서, 표만 쓰겠다는 선택이
  // 화면에서 사라졌다 — 서버는 받는데 갈 길이 없었다.
  const fit = chosen === null ? null : preview.fits.find((item) => item.family === chosen)
  // 후보(식 하나짜리)와 혼합(서버가 `a+b` 키로 돌려준 것)을 가른다.
  const plain = preview.fits.filter((item) => !item.family.includes('+'))
  const blended =
    fit && blendWith !== ''
      ? (preview.fits.find((item) => item.family === `${fit.family}+${blendWith}`) ?? null)
      : null
  // **축 이름을 화면이 정하지 않는다.** 금속은 진응력·진소성변형률에, 고무는
  // 공칭에 맞춘다 — 그래프 축이 "진소성변형률" 이라고 붙으면 그것은 거짓말이고,
  // 그 거짓말은 화면에서만 보인다. 식 없이 표만 쓸 때는 소성 표라서 금속 축이다.
  //
  // **단위는 표에서 읽는다.** 손으로 적었더니 `(%)` 가 남았다 — v1.88.0 에
  // 변형률 표시가 %에서 무차원으로 바뀌면서 값은 0.02 가 됐는데 축은 계속
  // `(%)` 라고 적고 있었다. 0.02 를 0.02% 로 읽으면 100배다.
  const xLabel = axisLabel(fit?.x_label ?? '진소성변형률', '1', 'strain')
  const yLabel = axisLabel(fit?.y_label ?? '진응력', 'Pa')
  // 늘리기 칸에 붙일 축 이름. 그래프 축과 달리 단위 접미사가 없다.
  const stretchAxis = fit?.x_label ?? '진소성변형률'
  // **늘릴 수 있는 식인가.** 늘리는 것은 소성 표를 만드는 일이라 `hardening`
  // 에서만 뜻이 있다. 서버도 같은 이유로 저장을 거절하므로(MNX-FITTING-0014)
  // 여기서 안 잠그면 **보여 준 것을 저장 못 하는** 상태가 된다.
  //
  // 식을 안 고른 상태(표만 쓰기)에서도 잠근다 — 늘릴 근거가 되는 식이 없다.
  const stretchable = fit !== null && fit !== undefined && fit.block === 'hardening'
  // 표시 단위로 맞춘다. 축만 바꾸고 점을 안 바꾸면 1000배 어긋난다.
  const shown = (points: [number, number][]): [number, number][] =>
    points.map(([x, y]) => [toDisplay(x, '1', 'strain'), toDisplay(y, 'Pa')])

  /**
   * 대표 곡선을 만든 **원곡선들**. 뒤에 흐리게 깔린다.
   *
   * 평균선 하나로는 「셋이 겹쳐 있다」와 「하나가 딴 데로 가서 평균이 끌려갔다」
   * 가 똑같이 생겼다 — 그 둘을 가르는 것이 이 그림의 목적이다.
   */
  const raw = (preview.members ?? []).map((member) => ({
    label: member.record_name,
    points: shown(member.points as [number, number][]),
  }))
  // **평균이 아니면 평균을 곁에 깐다** — 얼마나 물러섰는지(또는 올라섰는지) 견줘 보라고.
  const basisLabel = preview.basis_label ?? '평균'
  const reference = (preview.reference_points ?? []) as [number, number][]
  // 원곡선들과 섞여 보이지 않게 **회색 점선**으로 — 같은 파랑이면 어느 것이 평균인지 모른다.
  const background =
    reference.length > 0
      ? [
          ...raw,
          {
            label: '평균(참고)',
            points: shown(reference),
            tone: 'stroke-zinc-500 dark:stroke-zinc-300',
            dashed: true,
          },
        ]
      : raw
  const sourceLabel =
    preview.sample_count === 1
      ? '시편 1개의 곡선'
      : basisLabel === '평균'
        ? '대표 곡선'
        : `대표 곡선 · ${basisLabel}`

  return (
    <div className="mb-6 rounded-md border">
      <header className="flex flex-wrap items-center gap-2 border-b p-3">
        <h3 className="font-medium">경화식 후보</h3>
        {raw.length > 1 && (
          // **줄였다는 것은 화면이 말한다.** 뒤에 깔린 선이 원본 그대로인 줄
          // 알면, 뾰족한 데가 없는 것을 데이터의 성질로 읽는다.
          <span className="text-muted-foreground ml-auto text-xs">
            뒤의 흐린 선 {raw.length}개가 <b>시편별 원곡선</b>입니다 — 그리기 좋게 솎았습니다.
          </span>
        )}
        <span className="text-muted-foreground text-sm">
          {/* 1개짜리를 '대표 곡선' 이라 쓰면 여러 시편의 평균으로 읽힌다. */}
          {preview.sample_count === 1
            ? `시편 1개의 곡선 ${preview.source_points.length}점`
            : `시편 ${preview.sample_count}개의 대표 곡선(${basisLabel}) ${preview.source_points.length}점`}
        </span>
        <Button size="sm" className="ml-auto" onClick={onSave}>
          <Plus className="size-3.5" />
          이 값으로 카드 생성
        </Button>
      </header>

      <div className="space-y-4 p-3">
        {/* **눈으로 보고 정하는 값들이다.** 저장 모달에 있었을 때는 숫자를
            타이핑하고 저장한 뒤에야 결과를 봤다 — 194 MPa 가 갈리는 결정을
            눈 감고 내리는 셈이었다. */}
        {/* 섞기는 여기 없다 — 후보 박스의 「섞기」 로 상대를 고르고, 비중은 아래
            혼합 줄에서 정한다. 위에 셀렉트로 두었더니 「두 식을 고르는 방식이
            둘」 이라 헷갈렸다(2026-09-11 VOC). */}
        <div className="bg-muted/40 grid gap-3 rounded-md p-3">
          <div className="space-y-1.5">
            {/* **축 이름을 하드코딩하지 않는다.** 고무는 공칭 변형률이고, 여기에
                "진소성변형률" 이라고 붙으면 그것은 거짓말이다. 식이 자기 축을
                선언하므로(ADR 0013) 그것을 그대로 쓴다. */}
            <Label htmlFor="extrapolate" title="시험이 준 구간 밖까지 식으로 그려 봅니다. 저장하면 그 구간이 소성 표에 들어갑니다.">
              시험 구간 밖까지 연장 ({stretchAxis})
            </Label>
            <Input
              id="extrapolate"
              inputMode="decimal"
              placeholder={stretchable ? '비우면 측정 구간까지만' : '이 식은 늘리지 않습니다'}
              value={stretchable ? extrapolate : ''}
              onChange={(event) => onExtrapolate(event.target.value)}
              disabled={!stretchable}
            />
            <p className="text-muted-foreground text-xs">
              {stretchable ? (
                <>
                  인장시험은 <b>네킹까지</b>만 줍니다(강판이면 0.1~0.25). 충돌 해석은
                  0.5~1.5 를 씁니다 — 그래프의{' '}
                  <b>세로선 오른쪽이 식이 지어낸 구간</b>입니다.
                </>
              ) : fit ? (
                <>
                  <b>{fit.label}</b> 은 소성 표를 만드는 식이 아닙니다. 덱의
                  초탄성 블록은 표가 아니라 <b>계수</b>를 받으므로 늘릴 자리가
                  없습니다.
                </>
              ) : (
                <>
                  <b>식을 골라야 늘릴 수 있습니다.</b> 표만 저장하면 측정한 점이
                  그대로 덱에 실리고, 그 밖을 채울 근거가 없습니다.
                </>
              )}
            </p>
          </div>

        </div>

        {reference.length > 0 && (
          <p className="text-muted-foreground text-xs">
            아래 그림의 <b>회색 점선이 평균</b>입니다 — 고른 대표 곡선({basisLabel})이 평균에서
            얼마나 물러섰는지 견줘 보세요.
          </p>
        )}

        {/* 근거 시험들의 경고 — 저장하면 카드 근거에 그대로 남는다(2026-11-14). */}
        <WarningList
          title="근거 시험의 경고 — 카드에 남음"
          className="text-xs"
          items={preview.warnings ?? []}
        />

        {preview.notes.length > 0 && (
          <ul className="text-muted-foreground space-y-1 text-xs">
            {preview.notes.map((note) => (
              <li key={note} className="border-l-2 pl-2">
                {note}
              </li>
            ))}
          </ul>
        )}

        {/* **순서만 준다. 고르지는 않는다.** 적합 구간에서 비슷한 두 식이 그
            밖에서 갈린다 — 어디까지 쓸 것인지는 해석하는 사람이 안다. */}
        {/* **혼합은 후보 목록에 안 선다.** 후보처럼 생긴 박스를 누르면 주식이
            되어 버리고, 그러면 서버가 혼합을 빼고 답해 그래프가 사라진다.
            혼합은 「주식 + 상대」 라는 상태라 아래 결과 줄에 따로 그린다. */}
        <div className="grid gap-2 sm:grid-cols-3">
          {plain.map((item) => (
            <FitCard
              key={item.family}
              fit={item}
              active={item.family === fit?.family}
              partner={item.family === blendWith}
              onClick={() => onChoose(item.family)}
              // 주식이 있고 그것이 아닌 것만 상대가 될 수 있다.
              onBlend={
                fit && item.family !== fit.family
                  ? () => onBlendWith(item.family === blendWith ? '' : item.family)
                  : undefined
              }
            />
          ))}
          {/* **식을 안 쓰는 것도 선택이다.**
              솔버 덱의 소성 블록에 들어가는 것은 어느 쪽을 고르든 **표**다
              (`*PLASTIC` · `/FUNCT`). 식은 카드에 파라미터와 적합도로 남고
              덱에는 참고 주석으로 들어간다. 식이 안 맞는 재료 — 항복 근처가
              꺾이거나 이중 항복이 있는 것 — 에서는 억지로 맞춘 식보다 표가
              정확하다. */}
          <button
            type="button"
            onClick={() => onChoose(null)}
            className={`rounded-md border p-2 text-left ${
              chosen === null ? 'border-primary ring-primary/30 ring-2' : ''
            }`}
          >
            <p className="text-sm font-medium">식 없이 표만</p>
            <p className="text-muted-foreground mt-1 text-xs">
              측정한 곡선을 그대로 씁니다. 식이 안 맞는 재료에서는 이쪽이 정확합니다.
            </p>
          </button>
        </div>

        {fit && blendWith !== '' && (
          <BlendRow
            primary={fit}
            partner={plain.find((item) => item.family === blendWith) ?? null}
            blended={blended}
            weight={blendWeight}
            onWeight={onBlendWeight}
            onClear={() => onBlendWith('')}
          />
        )}

        {chosen === null && (
          <>
            <CurveChart
              points={shown(preview.source_points as [number, number][])}
              background={background}
              pointsLabel={sourceLabel}
              xLabel={xLabel}
              yLabel={yLabel}
              height={300}
            />
            <p className="text-muted-foreground text-xs">
              이 {preview.source_points.length}점이 그대로 카드의 표가 되고, 솔버
              덱에도 이 값이 들어갑니다. 식을 고르면 파라미터와 적합도가 카드에
              함께 남지만, <b>덱의 소성 블록은 어느 쪽이든 이 표입니다.</b>
            </p>
          </>
        )}

        {fit && (
          <>
            <CurveChart
              points={shown(preview.source_points as [number, number][])}
              background={background}
              // **저장될 곡선을 그린다.** 상대를 골랐으면 카드에 실리는 것은 혼합이다 —
              // 주식만 그려 두면 사람은 본 것과 다른 카드를 받는다.
              overlay={{
                points: shown((blended ?? fit).curve as [number, number][]),
                label: `${(blended ?? fit).label} 적합`,
              }}
              pointsLabel={sourceLabel}
              xLabel={xLabel}
              yLabel={yLabel}
              height={300}
              // 늘려 그린 때만 긋는다. 안 늘렸으면 경계가 곧 곡선 끝이라 선이 겹친다.
              marker={
                fit.extrapolated_to === null || fit.extrapolated_to === undefined
                  ? undefined
                  : { x: fit.strain_max, label: '여기까지 시험' }
              }
            />

            {fit.extrapolated_to != null && (
              <p className="text-muted-foreground text-xs">
                세로선 오른쪽 <b>{fit.strain_max.toPrecision(2)} ~{' '}
                {fit.extrapolated_to.toPrecision(2)}</b> 구간은 측정한 것이 아니라{' '}
                <b>{fit.label} 이 지어낸 값</b>입니다. 식마다 여기서 갈리므로, 후보를
                바꿔 가며 끝값을 견주고 정하세요.
              </p>
            )}

            <div>
              <h4 className="mb-1.5 text-sm font-medium">{fit.label} 파라미터</h4>
              <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                {fit.parameters.map((item) => (
                  <div key={item.name} className="rounded-md border p-2">
                    <p className="font-mono text-xs">{item.name}</p>
                    <p className="tabular-nums">{formatScalar(item.value, item.si_unit)}</p>
                    {/* **경계에 붙으면 그 값은 데이터가 정한 것이 아니다.** */}
                    <p className="text-muted-foreground mt-0.5 font-mono text-[11px]">
                      [{item.lower.toPrecision(3)}, {item.upper.toPrecision(3)}]
                    </p>
                  </div>
                ))}
              </div>
            </div>

            <ul className="text-muted-foreground space-y-1 text-xs">
              {fit.notes.map((note) => (
                <li key={note} className="border-l-2 pl-2">
                  {note}
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
    </div>
  )
}

function FitCard({
  fit,
  active,
  partner = false,
  onClick,
  onBlend,
}: {
  fit: Fit
  active: boolean
  /** 주식에 섞을 상대로 골라져 있는가. */
  partner?: boolean
  onClick: () => void
  /** 있으면 「섞기」 단추가 선다 — 주식이 정해졌고 이것이 그 주식이 아닐 때. */
  onBlend?: () => void
}) {
  const poor = fit.relative_rmse >= NOTABLE_RMSE
  // **단추 안에 단추를 두지 않는다.** 카드 전체가 하나의 <button> 이었는데,
  // 그 안에 「섞기」 를 넣으면 HTML 이 아니다 — 겉을 div 로 두고 둘을 나란히 둔다.
  return (
    <div
      className={`rounded-md border transition ${
        active
          ? 'border-primary bg-primary/5'
          : partner
            ? 'border-primary/60 border-dashed bg-primary/[0.03]'
            : 'hover:bg-muted/40'
      }`}
    >
      <button type="button" onClick={onClick} className="w-full p-3 text-left">
        <div className="flex items-center gap-2">
          <span className="font-medium">{fit.label}</span>
          {active && <Check className="text-primary size-3.5" />}
          {partner && (
            <span className="text-primary rounded border border-current px-1 text-[10px]">
              섞는 상대
            </span>
          )}
          {poor && <AlertTriangle className="size-3.5 text-amber-600 dark:text-amber-500" />}
        </div>
      <dl className="text-muted-foreground mt-1 space-y-0.5 text-xs">
        <div className="flex justify-between">
          <dt>상대 RMSE</dt>
          <dd className={`tabular-nums ${poor ? 'font-medium text-amber-700' : ''}`}>
            {(fit.relative_rmse * 100).toPrecision(3)}%
          </dd>
        </div>
        <div className="flex justify-between">
          <dt>R²</dt>
          <dd className="tabular-nums">{fit.r_squared.toFixed(5)}</dd>
        </div>
        <div className="flex justify-between">
          <dt>최대 잔차</dt>
          <dd className="tabular-nums">{formatScalar(fit.max_residual, 'Pa')}</dd>
        </div>
      </dl>
      </button>
      {onBlend && (
        <div className="border-t px-3 py-1.5">
          <button
            type="button"
            onClick={onBlend}
            aria-label={`${fit.label} ${partner ? '혼합 해제' : '혼합'}`}
            className="text-muted-foreground hover:text-foreground flex items-center gap-1 text-xs"
          >
            <Blend className="size-3" />
            {partner ? '혼합 해제' : '고른 식과 혼합'}
          </button>
        </div>
      )}
    </div>
  )
}

/**
 * 혼합 결과 줄 — **고르는 것이 아니라 고른 상태다.**
 *
 * 주식과 상대가 정해지면 서버가 섞은 곡선을 하나 더 돌려준다. 그것은 후보가
 * 아니라 「이대로 저장된다」 는 결과라, 후보 박스와 다른 모양으로 아래에 둔다.
 * 비중 슬라이더는 여기 있다 — 움직이면 위 그래프의 곡선 끝이 움직인다.
 */
function BlendRow({
  primary,
  partner,
  blended,
  weight,
  onWeight,
  onClear,
}: {
  primary: Fit
  partner: Fit | null
  /** 서버가 돌려준 혼합. 아직 안 왔으면 `null`. */
  blended: Fit | null
  weight: number
  onWeight: (value: number) => void
  onClear: () => void
}) {
  const poor = blended !== null && blended.relative_rmse >= NOTABLE_RMSE
  return (
    <div
      role="group"
      aria-label="혼합"
      className="border-primary/60 bg-primary/[0.03] space-y-2 rounded-md border p-3"
    >
      <div className="flex flex-wrap items-center gap-2">
        <Blend className="text-primary size-4" />
        <span className="font-medium">
          {primary.label} <span className="tabular-nums">{weight.toFixed(2)}</span> +{' '}
          {partner?.label ?? '…'}{' '}
          <span className="tabular-nums">{(1 - weight).toFixed(2)}</span>
        </span>
        {blended ? (
          <span className="text-muted-foreground text-xs tabular-nums">
            상대 RMSE {(blended.relative_rmse * 100).toPrecision(3)}% · R²{' '}
            {blended.r_squared.toFixed(5)}
            {poor && (
              <AlertTriangle className="ml-1 inline size-3.5 text-amber-600 dark:text-amber-500" />
            )}
          </span>
        ) : (
          <span className="text-muted-foreground text-xs">섞는 중…</span>
        )}
        <Button size="sm" variant="ghost" className="ml-auto" onClick={onClear}>
          <X className="size-3.5" />
          안 섞음
        </Button>
      </div>
      <input
        aria-label="섞는 비중"
        type="range"
        min={0}
        max={1}
        step={0.05}
        value={weight}
        onChange={(event) => onWeight(Number(event.target.value))}
        className="w-full"
      />
      <p className="text-muted-foreground text-xs">
        <b>데이터가 이 비중을 정해 주지 않습니다</b> — 적합 구간에서는 어느 값이든 비슷하게
        맞으므로, 늘린 구간에서 얼마나 보수적으로 볼지가 정합니다. 이 줄이 그대로 카드에
        실립니다.
      </p>
    </div>
  )
}

function KindChip({
  active,
  onClick,
  children,
}: {
  active: boolean
  onClick: () => void
  children: React.ReactNode
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      className={`rounded-full border px-2 py-0.5 text-xs ${
        active ? 'bg-primary text-primary-foreground border-primary' : 'hover:bg-muted'
      }`}
      onClick={onClick}
    >
      {children}
    </button>
  )
}

function CardList({
  cards,
  loading,
  onChanged,
  onError,
}: {
  cards: PropertyCard[]
  loading: boolean
  onChanged: () => void
  onError: (error: Error) => void
}) {
  // **확정은 자료 관리자가 한다**(ADR 0035). 등록자가 스스로 확정하면 검토의 뜻이
  // 없다 — 확정된 카드는 다른 시스템으로 넘어가는 공식 물성이다. 단추를 미리 가린다.
  const { user } = useAuth()
  const steward = isDataSteward(user)
  // 카드마다 부르지 않는다 — 목록에 20장이 있으면 같은 요청이 20번 나간다.
  const formats = useResource(() => fittingApi.formats(), [])
  // **화면이 물성의 이름을 모른다.** 무엇을 그릴지는 이 선언이 정한다.
  const blocks = useResource(() => fittingApi.blocks(), [])
  const specs = blocks.data ?? []
  const [renaming, setRenaming] = useState<string | null>(null)
  // **사용 중지는 한 번 묻는다.** 확정된 값을 쓰지 못하게 만드는 일이고, 되살려도
  // 초안으로만 돌아온다 — 확정을 다시 받아야 한다.
  const [stopping, setStopping] = useState<PropertyCard | null>(null)
  // **확정을 부탁할 길**(2026-10-15) — 확정은 자료 관리자만 하는데, 만든 사람은 누구에게
  // 말해야 할지 몰랐다. 창은 목록 밖에 하나만 둔다.
  const [asking, setAsking] = useState<PropertyCard | null>(null)
  // **사유를 남길 자리**(2026-10-16) — 카드에 「반려」 가 없어, 확정하지 않는 까닭을 말로 붙인다.
  const [commenting, setCommenting] = useState<PropertyCard | null>(null)
  // **기본은 접힌다.** 카드마다 블록 값을 전부 펼치면 한 장이 화면 절반을 먹는다.
  const [opened, setOpened] = useState<Set<string>>(new Set())
  // **종류로 가른다.** 경화식·선형탄성구간·점탄성·재료 기본 정보가 한 목록에 섞이면
  // 이름만으로는 안 보인다(2026-09-05). 칩은 카드가 실제로 든 종류만 선다.
  const [kind, setKind] = useState<string | null>(null)
  const kinds = useMemo(() => {
    const counts = new Map<string, number>()
    for (const card of cards) {
      const one = cardKind(card, specs)
      counts.set(one, (counts.get(one) ?? 0) + 1)
    }
    return [...counts.entries()]
  }, [cards, specs])
  const shown = kind === null ? cards : cards.filter((card) => cardKind(card, specs) === kind)
  const toggle = (id: string) =>
    setOpened((now) => {
      const copy = new Set(now)
      if (copy.has(id)) copy.delete(id)
      else copy.add(id)
      return copy
    })

  async function act(action: () => Promise<unknown>) {
    try {
      await action()
      onChanged()
    } catch (caught) {
      onError(caught instanceof Error ? caught : new Error('처리하지 못했습니다.'))
    }
  }

  if (loading) return null
  if (cards.length === 0) {
    return (
      <div className="text-muted-foreground rounded-md border py-8 text-center text-sm">
        만든 카드가 없습니다.
      </div>
    )
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-medium">물성 카드</h3>
        {kinds.length > 1 && (
          <div role="group" aria-label="카드 종류" className="flex flex-wrap gap-1">
            <KindChip active={kind === null} onClick={() => setKind(null)}>
              전체 {cards.length}
            </KindChip>
            {kinds.map(([one, count]) => (
              <KindChip key={one} active={kind === one} onClick={() => setKind(one)}>
                {one} {count}
              </KindChip>
            ))}
          </div>
        )}
      </div>
      {shown.map((card) => (
        <div key={card.id} className="rounded-md border p-3">
          <RenameCardDialog
            card={card}
            open={renaming === card.id}
            onClose={() => setRenaming(null)}
            onSaved={() => {
              setRenaming(null)
              onChanged()
            }}
          />
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="icon"
              variant="ghost"
              className="size-6"
              aria-label={`${card.label} ${opened.has(card.id) ? '접기' : '펼치기'}`}
              onClick={() => toggle(card.id)}
            >
              {opened.has(card.id) ? (
                <ChevronDown className="size-4" />
              ) : (
                <ChevronRight className="size-4" />
              )}
            </Button>
            {/* 번호 — 같은 재료에 「인장 MD」 가 여러 장이라 한 장을 가리키는 손잡이(2026-10-16). */}
            <CodeChip code={card.code} />
            <span className="font-medium">{card.label}</span>
            {/* **이 카드가 언제 것인가.** 같은 재료에 카드가 쌓이면 그 물음이
                먼저 온다 — 어느 것이 최신인지 이름만으로는 안 보인다. */}
            <CreatedOn at={card.created_at} label="만듦" />
            <Badge
              variant={
                card.status === 'published'
                  ? 'default'
                  : card.status === 'deprecated'
                    ? 'outline'
                    : 'secondary'
              }
            >
              {STATUS_LABELS[card.status] ?? card.status}
            </Badge>
            <AskedBadge card={card} />
            {/* **시험에서 나온 카드와 같은 모양으로 그리면 안 된다.**
                시험종류가 비어 있으면 `· · 시편 0개` 로 보이는데, 그것은
                "시험이 지워졌다" 로 읽힌다. 무엇인지 말로 적는다. */}
            <span className="text-muted-foreground text-sm">
              {card.test_type_key === null ? (
                <span className="text-amber-700 dark:text-amber-500">
                  시험 없음 · 적어 둔 값
                </span>
              ) : (
                <>
                  {card.test_type_key} · {card.orientation}
                  {/* 어느 시험 온도의 카드인가(2026-11-15) — 근거에 적힌 것만. */}
                  {typeof card.source.temperature_k === 'number' &&
                    ` · ${temperatureText(card.source.temperature_k)}`}{' '}
                  · 시편 {String(card.source.sample_count ?? '?')}개 · {card.point_count}점
                </>
              )}
            </span>

            <div className="ml-auto flex gap-1">
              <ExportMenu
                card={card}
                formats={formats.data ?? []}
                onError={onError}
                siblings={cards}
              />
              <Button
                size="sm"
                variant="ghost"
                aria-label={`${card.label} 코멘트 남기기`}
                title="코멘트 남기기 — 확정하지 않는 사유 · 검토 의견 (값은 안 바뀝니다)"
                onClick={() => setCommenting(card)}
              >
                <MessageSquarePlus className="size-3.5" />
              </Button>
              {card.status === 'draft' && (
                <>
                  {/* **오타를 고치려고 적합을 다시 돌리게 하지 않는다.** */}
                  <Button
                    size="sm"
                    variant="ghost"
                    title={lockedTitle(card.access) ?? '이름·메모 편집 (값은 안 바뀝니다)'}
                    disabled={!canEdit(card.access)}
                    onClick={() => setRenaming(card.id)}
                  >
                    <Pencil className="size-3.5" />
                  </Button>
                  {steward && (
                    <Button
                      size="sm"
                      onClick={() => act(() => fittingApi.publish(card.id))}
                      title="확정 — 자료 관리자만. 올린 뒤에는 값을 바꿀 수 없습니다."
                    >
                      확정
                    </Button>
                  )}
                  {!steward && canEdit(card.access) && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => setAsking(card)}
                      title="확정 요청 — 자료 관리자에게 알립니다. 확정은 자료 관리자가 합니다."
                    >
                      확정 요청
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="ghost"
                    title={lockedTitle(card.access) ?? '초안 지우기'}
                    disabled={!canEdit(card.access)}
                    onClick={() => act(() => fittingApi.remove(card.id))}
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                </>
              )}
              {card.status === 'published' && steward && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => setStopping(card)}
                  title="사용 중지 — 지우지 않습니다. 이 값으로 해석이 돌았을 수 있습니다."
                >
                  사용 중지
                </Button>
              )}
              {/* **되살릴 길을 둔다.** 없으면 남는 방법이 같은 값으로 카드를 새로
                  만드는 것뿐인데, 그러면 만든 사람·만든 때가 실제와 달라진다. */}
              {card.status === 'deprecated' && steward && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => act(() => fittingApi.restore(card.id))}
                  title="초안으로 되살립니다 — 값은 그대로이고, 확정은 다시 받습니다."
                >
                  초안으로 복원
                </Button>
              )}
            </div>
          </div>

          {/* **화면이 물성의 이름을 모른다.** 선언이 무엇을 그릴지 정한다 —
              새 물성이 붙어도 이 파일은 안 고친다. */}
          {opened.has(card.id) ? (
            <div className="mt-2">
              <CardBlocks
                specs={specs}
                card={card}
                // 내가 남긴 코멘트 · 자료 관리자 — 서버와 같은 판정을 미리 본다.
                canRemoveRemark={(remark) =>
                  remark.kind === COMMENT && (steward || remark.created_by_id === user?.id)
                }
                onRemoveRemark={(remark) =>
                  void act(() => fittingApi.removeRemark(card.id, remark.id))
                }
              />
            </div>
          ) : (
            <div className="mt-1 flex flex-wrap items-center gap-1 pl-8">
              <BlockChips specs={specs} card={card} />
              <RemarkBadge card={card} />
            </div>
          )}
        </div>
      ))}

      {/* **한 번 묻는다.** 확정된 값을 앞으로 쓰지 않겠다는 결정이고, 되살려도
          초안으로만 돌아온다 — 확정을 다시 받아야 한다. 창은 목록 밖에 하나만
          둔다: 카드마다 그리면 같은 창이 수십 개 뜬다. */}
      <RemarkDialog
        card={commenting}
        onClose={() => setCommenting(null)}
        onSaved={() => {
          setCommenting(null)
          onChanged()
        }}
      />
      <AskDialog
        open={asking !== null}
        title={`「${asking?.label ?? ''}」 확정 요청`}
        body={
          <>
            이 초안을 확정해 달라고 자료 관리자에게 부탁합니다. 카드에 「확정 요청」 이 남고, 같은
            카드는 하루에 한 번만 보낼 수 있습니다.
          </>
        }
        onSend={async (note) => {
          if (!asking) return ''
          const result = await fittingApi.requestPublish(asking.id, note)
          onChanged()
          return askedMessage(result.notified)
        }}
        onClose={() => setAsking(null)}
      />
      <ConfirmDialog
        open={stopping !== null}
        title={`「${stopping?.label ?? ''}」 를 사용 중지합니다`}
        confirmLabel="사용 중지"
        body={
          <>
            앞으로 이 카드를 쓰지 않는다는 표시입니다. <b>지우지 않습니다</b> — 이미 이
            값으로 해석이 돌았을 수 있어 내보내기는 계속 됩니다.
            <br />
            되살릴 수 있지만 <b>초안으로</b> 돌아오고, 쓰려면 확정을 다시 받아야 합니다.
          </>
        }
        onConfirm={() => {
          const card = stopping
          setStopping(null)
          if (card) void act(() => fittingApi.deprecate(card.id))
        }}
        onClose={() => setStopping(null)}
      />
    </div>
  )
}

function SaveDialog({
  candidates,
  extrapolate,
  blendWith,
  blendWeight,
  open,
  materialId,
  group,
  family,
  testRunIds,
  basis,
  basisLabel,
  block,
  elastic,
  onClose,
  onSaved,
}: {
  /**
   * 비교 화면에서 정한 것. **여기서 다시 고르지 않는다** — 늘린 한계와 섞는
   * 비중은 곡선을 보면서 정하는 값이라, 그래프가 없는 모달에서 숫자만 바꾸면
   * 194 MPa 가 갈리는 결정을 눈 감고 내리게 된다.
   */
  extrapolate: string
  blendWith: string
  blendWeight: number
  /** 섞을 상대의 이름을 적기 위해서만 쓴다. */
  candidates: Fit[]
  open: boolean
  materialId: string
  /** 이 카드에 쓸 시험. **`null` 이면 채택된 전부.** */
  testRunIds: string[] | null
  /** 대표 곡선의 기준. `null` 이면 평균 — 요청에 안 싣는다. */
  basis: CurveBasis | null
  /** 미리보기가 준 기준의 이름 — 「하한 — 평균 - 2σ」. */
  basisLabel: string
  group: GroupKey
  family: string | null
  /** 어느 블록의 카드인가 — 소성 표를 다시 고르는 것은 탄소성(hardening)에만 뜻이 있다. */
  block: string
  /** 비워 두면 카드에 들어갈 값들. **적합 응답이 준 그대로다.** */
  elastic: InheritedValue[]
  onClose: () => void
  onSaved: () => void
}) {
  const [label, setLabel] = useState('')
  const [poisson, setPoisson] = useState('')
  const [density, setDensity] = useState('')
  const [note, setNote] = useState('')
  // **기본은 곡률 50점**(2026-09-18 요청). 전에는 「안 고르면 안 건다」 였고, 그래서
  // 처리 단계의 300점 표가 그대로 솔버로 나갔다 — 솔버는 20~60점이 보통이고, 300점은
  // 실측 잡음을 그대로 실어 접선계수가 뒤집히는 구간을 만든다. 처리 단계의 300 은
  // 통계·적합의 입력이라 그대로 두고, 카드에 굳힐 때 줄인다. 결정이 안 보이는 것은
  // 아니다 — `source.resample` 과 덱 머리글에 「300점에서 50점으로(곡률)」 가 남는다.
  // 소성 표가 없는 블록(초탄성·유변)에는 뜻이 없어 안 건다.
  const plasticTable = block === 'hardening'
  const [resampleOn, setResampleOn] = useState(plasticTable)
  const [resampleMethod, setResampleMethod] = useState('')
  const [resamplePoints, setResamplePoints] = useState('50')
  // 방법 목록은 서버가 준다 — 차례가 곧 추천 순서라 첫 것을 기본으로 든다.
  const methods = useResource(() => fittingApi.resampleMethods(), [])
  useEffect(() => {
    if (resampleMethod === '' && methods.data?.length) setResampleMethod(methods.data[0].key)
  }, [methods.data, resampleMethod])
  const [error, setError] = useState<Error | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    // **이름에 기준을 붙여 둔다** — 「인장 MD」 두 장이 평균과 하한이면 목록에서 못 가른다.
    if (open)
      // **시험 온도도 이름에**(2026-11-15) — 「인장시험 MD · 80 °C」. 미기재면 안 붙인다.
      setLabel(
        `${group.test_type_label} ${group.orientation}${temperatureSuffix(group.temperature_k)}${basisSuffix(basis ?? { kind: 'mean' })}`
      )
  }, [open, group, basis])
  // **열 때 앞 카드의 값을 비운다**(2026-11-15 전반 점검). 이 창은 묶음이 있는 동안 계속 살아
  // 있어, 앞 카드에 적은 푸아송비 · 밀도 · 메모가 다음 카드(다른 방향 · 다른 블록)에 채워져
  // 있었다 — 빈칸이 「재료에서 물려받음」 이라 못 보고 누르면 앞 카드의 값이 덮어 실렸다.
  useEffect(() => {
    if (!open) return
    setPoisson('')
    setDensity('')
    setNote('')
    setError(null)
  }, [open, group.test_type_key, group.orientation, group.temperature_k, block])

  async function submit() {
    setBusy(true)
    setError(null)
    try {
      await fittingApi.create({
        material_id: materialId,
        test_type_key: group.test_type_key,
        orientation: group.orientation,
        temperature_k: group.temperature_k,
        label,
        family,
        // 비우면 채택된 전부. 뺀 것이 있으면 그 사실이 카드 근거에 남는다.
        test_run_ids: testRunIds,
        // 평균이면 안 싣는다 — 전과 같은 카드는 전과 같은 근거를 든다.
        basis,
        // **빈칸은 보내지 않는다.** 0.3 으로 채우면 그것이 측정값인지 기본값인지
        // 나중에 알 수 없다.
        poisson_ratio: poisson === '' ? null : Number(poisson),
        density: densityToSi(density),
        blend_with: blendWith === '' ? null : blendWith,
        blend_weight: blendWith === '' ? null : blendWeight,
        extrapolate_to: extrapolate === '' ? null : Number(extrapolate),
        // 끄면 안 건다 — 측정 그대로(처리 단계의 점 수) 나간다.
        resample_method: plasticTable && resampleOn ? resampleMethod : null,
        resample_points: plasticTable && resampleOn ? Number(resamplePoints) : null,
        note: note === '' ? null : note,
      })
      onSaved()
    } catch (caught) {
      setError(caught instanceof Error ? caught : new Error('저장에 실패했습니다.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>물성 카드 생성</DialogTitle>
          <DialogDescription>
            초안으로 저장됩니다. 확정은 자료 관리자가 하고, 확정한 뒤에는 값을 바꿀 수
            없습니다.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          <div className="space-y-1.5">
            <Label htmlFor="card-label">이름</Label>
            <Input
              id="card-label"
              value={label}
              onChange={(event) => setLabel(event.target.value)}
            />
            {/* **무엇으로 만든 곡선인지 저장 전에 한 번 더.** 비교 화면에서 고른 것이지만,
                이름만 보고 누르면 하한 카드를 평균인 줄 알고 만든다. */}
            <p className="text-muted-foreground text-xs">
              대표 곡선: <b className="text-foreground">{basisLabel}</b>
              {basis && basis.kind !== 'median' && ' — 곡선에만 적용, 탄성계수·밀도는 그대로'}
            </p>
          </div>

          {/* **빈칸이 곧 '물려받는다' 는 뜻이다.** 값은 적합 응답이 준다 — 재료 API
              를 따로 부르면 상속 규칙이 두 벌이 된다. */}
          <InheritedFields
            rows={elastic}
            idPrefix="save"
            poisson={poisson}
            density={density}
            onPoisson={setPoisson}
            onDensity={setDensity}
          />

          {/* **여기서는 확인만 한다.** 늘린 한계도 섞는 비중도 그래프를 보며
              정하는 값이라, 곡선이 없는 이 자리에서 숫자만 바꾸면 무엇이 달라지는지
              모르는 채 정하게 된다. 고치려면 비교 화면으로 돌아간다. */}
          <div className="bg-muted/40 space-y-1 rounded-md p-3 text-xs">
            <p className="text-sm font-medium">비교 화면에서 정한 것</p>
            <p>
              <span className="text-muted-foreground">늘릴 한계</span>{' '}
              {extrapolate === '' ? (
                <b>측정 구간까지만</b>
              ) : (
                <b>진소성변형률 {extrapolate} 까지</b>
              )}
            </p>
            <p>
              <span className="text-muted-foreground">섞을 식</span>{' '}
              {blendWith === '' ? (
                <b>안 섞음</b>
              ) : (
                <b>
                  {candidates.find((item) => item.family === blendWith)?.label ?? blendWith}{' '}
                  비중 {blendWeight.toFixed(2)}
                </b>
              )}
            </p>
            <p className="text-muted-foreground pt-1">
              바꾸려면 이 창을 닫고 <b>비교 화면</b>에서 조정하세요 — 곡선이 함께
              움직이는 것을 보고 정하는 값입니다.
            </p>
          </div>

          {/* ── 점 수 맞추기 ─────────────────────────────────────────────
              **다 만들어진 곡선에서 마지막에 한 번 고른다.** 앞 단계에서 맞추려면
              읽는 규칙에 「몇 점으로 낼까」 를 넣어야 하는데, 그 값은 해석이 요구하는
              것이지 측정의 성질이 아니다.

              카드에 굳힌다 — 내보낼 때마다 다시 뽑으면 같은 카드가 형식마다 다른
              표를 낸다. */}
          {plasticTable && (
            <div className="space-y-2 rounded-md border p-3">
              <label className="flex items-center gap-2 text-sm font-medium">
                <input
                  type="checkbox"
                  checked={resampleOn}
                  onChange={(event) => setResampleOn(event.target.checked)}
                />
                소성 표의 점 수 일치
              </label>
              {!resampleOn && (
                <p className="text-muted-foreground text-xs">
                  끄면 <b>측정 그대로</b>(처리 단계의 점 수, 보통 300점) 나갑니다. 솔버는
                  20~60점이면 충분하고, 점이 많으면 실측 잡음이 표에 그대로 실립니다.
                </p>
              )}
              {resampleOn && (
                <div className="space-y-2">
                  <div className="grid gap-2 sm:grid-cols-[minmax(0,1fr)_120px]">
                    <div className="space-y-1.5">
                      <Label htmlFor="resample-method">어떻게 고를까</Label>
                      <select
                        id="resample-method"
                        className="border-input bg-background h-9 w-full rounded-md border px-2 text-sm"
                        value={resampleMethod}
                        onChange={(event) => setResampleMethod(event.target.value)}
                      >
                        {(methods.data ?? []).map((one) => (
                          <option key={one.key} value={one.key}>
                            {one.label}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="resample-points">점 수</Label>
                      <Input
                        id="resample-points"
                        type="number"
                        min={2}
                        max={2000}
                        value={resamplePoints}
                        onChange={(event) => setResamplePoints(event.target.value)}
                      />
                    </div>
                  </div>
                  {/* **무엇을 하는 방법인지 서버가 적어 준다.** 화면이 베껴 두면 새
                      방법이 붙을 때 설명만 옛것으로 남는다. */}
                  <p className="text-muted-foreground text-xs">
                    {(methods.data ?? []).find((one) => one.key === resampleMethod)?.help}
                  </p>
                  <p className="text-muted-foreground text-xs">
                    측정 구간 <b>안에서만</b> 고릅니다 — 늘리는 것은 위의 「늘릴 한계」 가
                    하는 다른 일입니다. 몇 점에서 몇 점으로 줄였는지는 카드 근거와 덱
                    머리글에 남습니다.
                  </p>
                </div>
              )}
            </div>
          )}

          <div className="space-y-1.5">
            <Label htmlFor="note">메모</Label>
            <Input
              id="note"
              value={note}
              onChange={(event) => setNote(event.target.value)}
            />
          </div>

          <p className="text-muted-foreground text-xs">
            경화식: <b>{family ?? '없음 — 표만 저장합니다'}</b>. 많은 솔버가 식보다
            표를 그대로 받습니다.
          </p>
        </div>

        <ErrorNotice error={error} />

        <DialogFooter>
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            취소
          </Button>
          <Button onClick={submit} disabled={busy || label.trim() === ''}>
            초안으로 저장
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

/**
 * 이 칸이 비었을 때 무엇이 들어가는가.
 *
 * **없다는 사실만 알려 주고 길을 안 주면 결국 다시 헤맨다.** 그래서 어디에
 * 채우면 되는지까지 적는다.
 */
/**
 * 초안 카드의 이름·메모 고치기.
 *
 * **불변이 오타까지 지키고 있었다.** 값(`elastic`·`hardening`·`table`)은 못
 * 바꾸는 것이 맞다 — 그래야 "이 카드가 무엇으로 나왔나" 에 항상 답할 수 있다.
 * 그런데 이름을 고칠 길도 없어서, 오타 하나에 카드를 지우고 적합을 다시 돌려야
 * 했다. 그건 불변이 지키려던 것과 아무 상관이 없다.
 *
 * 확정된 카드는 이름도 못 바꾼다. 그 이름으로 덱이 이미 나갔을 수 있다.
 */
function RenameCardDialog({
  card,
  open,
  onClose,
  onSaved,
}: {
  card: PropertyCard
  open: boolean
  onClose: () => void
  onSaved: () => void
}) {
  const [label, setLabel] = useState(card.label)
  const [note, setNote] = useState(card.note ?? '')
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)

  useEffect(() => {
    if (open) {
      setLabel(card.label)
      setNote(card.note ?? '')
      setFailure(null)
    }
  }, [open, card])

  async function submit() {
    setBusy(true)
    setFailure(null)
    try {
      await fittingApi.update(card.id, { label, note: note === '' ? null : note })
      onSaved()
    } catch (error) {
      setFailure(error instanceof ApiError ? error.message : '저장하지 못했습니다.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>카드 이름 편집</DialogTitle>
          <DialogDescription>
            이름과 메모만 바뀝니다. <b>값은 못 바꿉니다</b> — 다시 적합하려면 새 카드를
            만드세요.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          <div className="space-y-1.5">
            <Label htmlFor="rename-label">이름</Label>
            <Input
              id="rename-label"
              value={label}
              onChange={(event) => setLabel(event.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="rename-note">메모</Label>
            <Input
              id="rename-note"
              value={note}
              onChange={(event) => setNote(event.target.value)}
            />
          </div>
          {failure && <p className="text-destructive text-sm">{failure}</p>}
        </div>

        <DialogFooter>
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            취소
          </Button>
          <Button onClick={submit} disabled={busy || label.trim() === ''}>
            저장
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
