/**
 * 처리 패널 — 단계를 쌓고, **저장 전에** 결과를 보고, 근거와 함께 저장한다.
 *
 * ## 왜 미리보기가 먼저인가
 *
 * 처리가 잘못되면 곡선이 조용히 이상해진다. 오류가 아니라 **그럴듯한 다른
 * 곡선**이 나오고, 그것으로 적합한 물성이 그대로 해석에 들어간다. 형식
 * 프로파일에서 같은 판단을 했다(ADR 0005) — 저장하기 전에 돌려 볼 수 있어야 한다.
 *
 * ## 왜 근거를 값 옆에 붙이는가
 *
 * "탄성계수 205 GPa" 만 있으면 반년 뒤 그 값을 설명할 수 없다. 어느 구간의 몇
 * 점을 무슨 방법으로 쟀는지가 함께 있어야 한다. 서버가 단계마다 `notes` 를
 * 만들어 주므로 화면은 **버리지 않고 보여 주기만** 하면 된다.
 *
 * ## 폼을 여기서 그리지 않는다
 *
 * 입력 칸은 서버의 `ParamSpec` 에서 온다. 목록을 여기에 적으면 계산을 추가할
 * 때 두 곳을 고쳐야 하고, 그러면 한 곳을 빠뜨린다 — 새 물성 하나가 파일 2~3개로
 * 끝나야 한다는 원칙(D7)이 프론트에서 깨지는 자리가 정확히 여기다.
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import {
  BookMarked,
  ChevronDown,
  ChevronUp,
  Circle,
  CircleCheck,
  Layers,
  Link2,
  Lock,
  Play,
  Plus,
  Save,
} from 'lucide-react'

import { RecipePicker } from '@/modules/processing/RecipePicker'
import { CurveChart } from '@/modules/tests/CurveChart'
import {
  isOptionalReference,
  isReference,
  isUsed,
  processingApi,
  referenceFor,
  referenceKey,
  referenceLabel,
  referencesFor,
} from '@/modules/processing/api'
import type {
  ProcessingPreview,
  ProcessingResult,
  ProcessingScalar,
  ProcessingStep,
  RecipeStep,
  StepParam,
} from '@/modules/processing/api'
import { ErrorNotice } from '@/shared/components/ErrorNotice'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/shared/components/ui/dialog'
import { Badge } from '@/shared/components/ui/badge'
import { Button } from '@/shared/components/ui/button'
import { Input } from '@/shared/components/ui/input'
import { Label } from '@/shared/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/shared/components/ui/select'
import { missingSteps } from '@/modules/processing/gaps'
import { STARTERS, missingStandard } from '@/modules/processing/standard'
import {
  blockersAt,
  columnsAt,
  stepIO,
  flowRows,
  stepSummary,
  insertionIndex,
  outOfOrder,
  vocabularyOf,
  withStep,
} from '@/modules/processing/flow'
import type { Blocker, Carried, CarryKind, StepIO } from '@/modules/processing/flow'
import { testsApi } from '@/modules/tests/api'
import {
  DIMENSION_LABELS,
  axisLabel,
  display,
  formatScalar,
  fromDisplay,
  toDisplay,
} from '@/shared/units'
import { BatchFromSteps } from '@/modules/processing/BatchFromSteps'
import { RightPanel } from '@/shared/layout/SidePanel'
import { WarningList } from '@/shared/components/WarningList'
import { useResource } from '@/shared/hooks/useResource'

interface Props {
  testRunId: string
  testTypeKey: string
  /**
   * 결과를 저장했다 — **시험 상세의 진행 띠 · 「결과」 배지가 다시 읽는다**(2026-11-28 전반 점검). 전에는
   * 저장해도 띠가 「처리 단계를 돌려 결과를 저장하세요」 로 남았다.
   */
  onSaved?: () => void
  curveKey: string | null
  /** 원본 곡선의 채널 키. 기준 열을 고를 때 쓴다. */
  sourceColumns: string[]
  /**
   * 그 채널의 이름·단위. **변수 목록이 `displacement` 를 '변위 (m)' 로 읽게
   * 하려면 필요하다** — 키만 보여 주면 무엇인지 코드를 읽어야 안다.
   */
  sourceChannels?: { key: string; label: string; si_unit: string }[]
  /**
   * 레시피를 올릴 수 있는 부서 — **내가 속한 부서 전부**(ADR 0035 3단계 — 전에는 관리자인
   * 부서만). 첫 것이 기본(내 소속)이다. 비어 있으면 '레시피로 저장' 을 감춘다 — 소속이
   * 없으면 서버가 등록 부서를 못 정한다.
   */
  managedWorkspaces?: { slug: string; name: string }[]
  /**
   * 이 시험이 딸린 재료. **「이 단계 그대로 여러 건에」 가 형제를 찾는 데 쓴다** —
   * 없으면 그 단추가 안 뜬다(어디에 걸지 모르는 채로 물을 수는 없다).
   */
  materialId?: string | null
}

/**
 * 인장을 처음 여는 사람이 바로 돌려 볼 수 있는 순서.
 *
 * **기본값을 두는 이유:** 빈 화면에서 단계를 하나씩 고르라고 하면, 무엇을 어떤
 * 순서로 놓아야 하는지 아는 사람만 쓸 수 있다. 정렬이 왜 필요한지는 보간이
 * 정렬을 전제한다는 것을 알아야 나오는 판단이다.
 *
 * 치수는 `@` 참조로 둔다 — 시편 기록에 있으면 그대로 돌고, 없으면 "시편 기록에
 * 그 값이 있는지 확인하세요" 로 실패한다. 0 을 채워 조용히 틀리는 것보다 낫다.
 */
/**
 * DMA 로 바로 돌려 볼 수 있는 순서.
 *
 * **DMA 는 인장과 사정이 정반대다.** 장비가 저장·손실 탄성률을 이미 계산해서
 * 주므로, 첫 단계가 만드는 것이 아니라 **채우는** 일이다 — `tan_delta` 는 선택
 * 채널이라 없는 파일이 있고, 없으면 Tg 판정이 통째로 막힌다.
 *
 * Tg 는 여기서 안 켠다. 정의가 셋인데 어느 것을 쓸지는 규격과 재료가 정하고,
 * 우리가 하나를 골라 두면 그것이 기본값처럼 굳는다.
 */
/**
 * 이어 붙인 값이 **어디서 왔는가.**
 *
 * 치수는 세 곳에 살 수 있다 — 이 시험이 잰 값 · 시편에 적힌 값 · 규격 공칭.
 * 안 보이면 사람이 "어느 게 맞느냐" 에 답할 수 없고, 그러면 그 자리가 조용히
 * 틀린다. 정본은 서버의 `Size.source` 다.
 */
const SOURCE_LABEL: Record<string, string> = {
  run: '이 시험이 잰 값',
  measured: '시편에 적힌 값',
  nominal: '규격 공칭',
  declared: '재료에 적은 값',
  // 조건은 제목이 이미 「시험 종류가 정한 칸」 이라 줄마다 또 적지 않는다.
}

const SOURCE_HELP: Record<string, string> = {
  run: '이 시험의 장비 파일이 들고 온 값입니다. 같은 시편이라도 시험마다 다를 수 있어 이 값이 먼저입니다.',
  measured: '시편 기록에 적힌 값입니다. 이 시험 파일에 치수가 없어서 여기서 왔습니다.',
  nominal: '시편 규격이 정한 공칭입니다. 시험에도 시편에도 잰 값이 없어서 여기서 왔습니다.',
  declared:
    '재료에 사람이 적어 둔 값입니다(문헌·규격). 잰 값이 아니므로, 곡선이 성겨 탄성계수를 못 잴 때 같은 자리에 씁니다.',
}

/** `ParamSpec` 의 기본값. 화면과 서버가 같은 값을 보게 하는 유일한 출처다. */
/**
 * 규격이 채운 옵션 하나를 사람이 읽는 말로 — 「굽힘 탄성률 (등가 E) 방법 = 접선」.
 * `null` 은 「비움」(굽힘의 하중 스팬이면 3점), `@` 는 참조다.
 */
function presetLabel(plugin: ProcessingStep | undefined, name: string, value: unknown): string {
  const param = plugin?.params.find((one) => one.name === name)
  const shown =
    value === null
      ? '비움'
      : isReference(value)
        ? `시편의 ${referenceLabel(value)}`
        : param?.type === 'choice'
          ? (param.choice_labels?.[String(value)] ?? String(value))
          : String(value)
  return `${plugin?.label ?? ''} ${param?.label ?? name} = ${shown}`.trim()
}

function defaults(plugin: ProcessingStep | undefined): Record<string, unknown> {
  const options: Record<string, unknown> = {}
  for (const param of plugin?.params ?? []) {
    if (param.default !== null && param.default !== undefined) options[param.name] = param.default
  }
  return options
}

/**
 * 겹쳐 그리는 단계 선의 색. **대표선(처리 결과)은 검정이고 이것들은 뒤에 깔린다.**
 *
 * 색을 돌려 쓰는 이유는 구별이지 예쁨이 아니다 — 단계가 넷 넘게 켜지는 일은
 * 드물고, 넘으면 처음 색으로 돌아간다. 그때는 범례가 구별해 준다.
 */
const STAGE_TONES = [
  'stroke-sky-600 dark:stroke-sky-400',
  'stroke-amber-600 dark:stroke-amber-400',
  'stroke-violet-600 dark:stroke-violet-400',
  'stroke-emerald-600 dark:stroke-emerald-400',
]

export function ProcessingPanel({
  testRunId,
  testTypeKey,
  curveKey,
  sourceColumns,
  sourceChannels = [],
  managedWorkspaces = [],
  materialId = null,
  onSaved,
}: Props) {
  const catalog = useResource(() => processingApi.steps(testTypeKey), [testTypeKey])
  const [steps, setSteps] = useState<RecipeStep[]>([])
  const [result, setResult] = useState<ProcessingPreview | null>(null)
  const [error, setError] = useState<Error | null>(null)
  const [busy, setBusy] = useState(false)
  /** 방금 저장한 결과. 있으면 단추가 「저장됨」 으로 잠긴다 — 고치거나 다시 돌리면 풀린다. */
  const [saved, setSaved] = useState<ProcessingResult | null>(null)
  /**
   * **불러온 레시피**(2026-10-03, 이슈 #2). 저장할 때 그 키를 보낸다 — 전에는 안 보내서
   * 결과가 어느 레시피로 나왔는지가 비었다. 단계를 고쳤는지는 서버가 견준다: 그대로면
   * 그 레시피의 결과로 잇고, 고쳤으면 이름에 「(단계 고침)」 만 남긴다.
   */
  const [fromRecipe, setFromRecipe] = useState<{ key: string; label: string } | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [axes, setAxes] = useState<{ x: string; y: string }>({
    x: 'strain_engineering',
    y: 'stress_engineering',
  })
  /**
   * 펴 둔 단계들. **하나만 펴지게 하지 않는다.**
   *
   * 처음에는 아코디언(한 번에 하나)이었다. 세로 길이는 줄었는데 "무엇으로
   * 설정됐지" 를 확인하려면 **하나하나 열어 봐야** 했다. 그건 접어 둔 뜻이
   * 없다 — 접기는 길이를 줄이려던 것이지 정보를 숨기려던 것이 아니다.
   *
   * 그래서 접힌 줄이 설정을 한 줄로 보여 주고(`stepSummary`), 펴는 것은 **고칠
   * 때**만 한다. 여럿을 나란히 펴 두고 견주는 것도 사람이 정한다.
   */
  const [open, setOpen] = useState<ReadonlySet<number>>(new Set())

  function toggleOpen(index: number) {
    setOpen((current) => {
      const next = new Set(current)
      if (!next.delete(index)) next.add(index)
      return next
    })
  }
  const [savingRecipe, setSavingRecipe] = useState(false)
  /** 「이 단계 그대로 여러 건에」 를 열었나. */
  const [batching, setBatching] = useState(false)
  /**
   * '돌려 보기' 를 눌러 본 적이 있는가.
   *
   * **누르기 전에는 조용히 있는다.** 단계를 쌓는 동안 아직 안 채운 칸이 붉게
   * 물들어 있으면 그건 경고가 아니라 배경이 되고, 진짜 문제가 났을 때 눈에
   * 안 띈다.
   */
  const [attempted, setAttempted] = useState(false)

  /**
   * 저장한 레시피를 다시 불러온다.
   *
   * **저장만 되고 불러올 수가 없었다.** 배치에는 걸 수 있었지만, 한 건을 열어
   * "지난번 그 순서로 다시" 를 할 방법이 없어서 매번 단계를 처음부터 쌓아야
   * 했다. 저장하는 이유의 절반이 그것인데 빠져 있었다.
   */
  const recipes = useResource(() => processingApi.recipes(testTypeKey), [testTypeKey])

  /**
   * 장비 파일이 준 시편 치수.
   *
   * **파일이 이미 갖고 있다.** Zwick 은 `a0`(두께)·`b0`(폭)을, TA DMA 는
   * `specimen_width`·`specimen_thickness` 를 적어 보낸다. 그런데 자동으로
   * 시편에 넣지 않는 규칙 때문에("사람이 잰 값을 파일이 조용히 바꾸면 안 된다")
   * **채우는 길 자체가 없었다** — 시편 41개 중 치수가 있는 것이 3개뿐이었고,
   * 그래서 처리가 첫 단계에서 막혔다. 덮어쓰기는 여전히 안 한다. 빈 칸만 채운다.
   */
  const dimensions = useResource(() => testsApi.instrumentDimensions(testRunId), [testRunId])
  /** 시편에 아직 없는 것 중 — 파일이 줄 수 있는 것과, 사람이 넣어야 하는 것. */
  const missing = (dimensions.data?.items ?? []).filter((item) => item.current_m === null)
  const fillable = missing.filter((item) => item.value_m !== null)
  const byHand = missing.filter((item) => item.value_m === null)

  async function fill() {
    setError(null)
    try {
      await testsApi.applyInstrumentDimensions(testRunId)
      dimensions.reload()
      await run()
    } catch (caught) {
      setError(caught instanceof Error ? caught : new Error('채우지 못했습니다.'))
    }
  }

  /**
   * 바깥에서 들어오는 값 — 시편 치수와 규격이 낸 단면적.
   *
   * **돌려 보기 전에 알아야 한다.** 이어 붙인 값이 몇인지 보여 주고 그 자리에서
   * 고칠 수 있어야 하는데, 그러려면 화면이 숫자를 갖고 있어야 한다.
   */
  const given = useResource(() => processingApi.inputs(testRunId), [testRunId])
  const inputs = useMemo(
    () => new Map((given.data ?? []).map((item) => [item.key, item])),
    [given.data]
  )

  const available = catalog.data ?? []
  const byId = useMemo(
    () => new Map(available.map((step) => [step.id, step])),
    [available]
  )

  /**
   * **시편 규격이 정한 처리 옵션**(2026-10-16). 전에는 처리 로직이 시험 종류로만 골라져서,
   * 굽힘이면 늘 「현」 이 깔렸다 — D790(접선) 시편을 그대로 돌리면 몇 % 다른 탄성률이 오류 없이
   * 남았다. 규격이 방법을 들고, 기본 순서를 깔 때 이것으로 채운다. 사람이 바꿔도 된다.
   */
  const standard = useResource(() => processingApi.defaults(testRunId), [testRunId])
  /** 규격 기준으로 채운 것 — **무엇을 어느 규격으로 채웠는지 말한다.** 안 말하면 사람은
   * 기본값인 줄 안다. 레시피를 불러오면 지운다(그때는 레시피가 정한다). */
  const [fromStandard, setFromStandard] = useState<{ standard: string; filled: string[] } | null>(
    null
  )

  useEffect(() => {
    // 표준 순서를 아는 종류(인장 · DMA · 레오미터 · 굽힘 · 압축)면 바로 돌려 볼 수 있는
    // 순서를 깔아 둔다. 다른 종류는 빈 상태에서 시작한다 — 아직 그 종류의 표준 순서를
    // 우리가 모른다(`STARTERS`).
    //
    // **기본값은 여기서 채운다.** 서버도 생략된 옵션에 기본값을 쓰지만, 화면이
    // 빈 칸을 보여 주면 사람은 "설정 안 됨" 으로 읽는다. 실제로 '변위 열' 이
    // '열을 고르세요' 로 비어 보였는데 서버는 displacement 로 잘 돌고 있었다 —
    // 화면과 서버가 서로 다른 것을 아는 상태다.
    //
    // **규격의 처리 옵션을 덮는다.** 그것이 오기 전에는 깔지 않는다 — 깐 뒤에 오면 사람이
    // 고치던 단계를 다시 덮게 된다. 못 받았으면(오류) 규격 없이 깐다.
    if (!available.length || standard.loading) return
    const starter: RecipeStep[] = STARTERS[testTypeKey] ?? []
    const preset = standard.data?.steps ?? {}
    const filled: string[] = []
    setSteps(
      starter.map((step) => {
        const plugin = byId.get(step.plugin)
        const rule = preset[step.plugin] ?? {}
        for (const [name, value] of Object.entries(rule)) {
          filled.push(presetLabel(plugin, name, value))
        }
        return { ...step, options: { ...defaults(plugin), ...step.options, ...rule } }
      })
    )
    setFromStandard(
      standard.data?.standard && filled.length
        ? { standard: standard.data.standard, filled }
        : null
    )
    setResult(null)
    setSaved(null)
    setFromRecipe(null)
  }, [testTypeKey, curveKey, available.length, byId, standard.loading, standard.data])

  /**
   * 그림이 **어느 단계의 것인가.** `null` 이면 마지막.
   *
   * 프레임은 표 하나라 모든 열이 x 축을 공유한다. 마지막 단계가 축을
   * 진소성변형률로 바꾸면 변위·하중도 그 격자로 다시 찍히고, 탄성 구간이
   * x=0 한 점으로 접히면서 **원본의 앞부분이 사라진 것처럼 보인다.** 전에는
   * 그것을 확인하려면 뒤 단계를 지우고 다시 돌리는 수밖에 없었다.
   */
  const [stageShown, setStageShown] = useState<number | null>(null)
  /** 겹쳐 볼 단계들. 비면 처리 결과 하나만 그린다. */
  const [compared, setCompared] = useState<number[]>([])

  /**
   * **가장 마지막에 보낸 요청의 답만 받는다**(2026-11-15 전반 점검).
   *
   * 「미리보기」 를 누르고 답이 오기 전에 옵션을 고치면 결과는 비워지는데, 늦게 온 옛 답이 다시
   * 채웠다 — 화면에는 옛 옵션의 값이 서고 「결과 저장」 은 지금의 단계로 나가, 본 값과 저장된
   * 값이 달랐다. 요청마다 번호를 매기고, 단계 · 곡선이 바뀌면 번호를 올려 앞의 답을 버린다.
   */
  const asked = useRef(0)
  useEffect(() => {
    asked.current += 1
  }, [steps, curveKey, testRunId])

  /** 그림만 다시 받는다. 단계 구성은 그대로다. */
  async function draw(next: { x: string; y: string }, stage: number | null) {
    const mine = ++asked.current
    try {
      const drawn = await processingApi.preview(
        { test_run_id: testRunId, source_curve_key: curveKey, steps },
        next,
        stage
      )
      if (mine === asked.current) setResult(drawn)
    } catch {
      // 그림을 못 바꿔도 **지금 보고 있는 것을 지우지 않는다** — 축을 잘못
      // 고른 순간 화면이 비면 되돌릴 자리도 사라진다.
    }
  }

  async function run(): Promise<ProcessingPreview | null> {
    // 누른 순간부터 부족한 곳을 붉게 짚는다.
    setAttempted(true)
    if (!steps.length) return null
    setBusy(true)
    setError(null)
    setSaved(null)
    setNotice(null)
    try {
      // **다시 돌리면 마지막으로 되돌린다.** 단계를 더하거나 지운 뒤라
      // 3번이 아까 그 3번이 아니다.
      setStageShown(null)
      const mine = ++asked.current
      const preview = await processingApi.preview(
        { test_run_id: testRunId, source_curve_key: curveKey, steps },
        axes
      )
      // 그 사이 단계를 고쳤으면 이 답은 지금 단계의 것이 아니다 — 버린다.
      if (mine !== asked.current) return null
      setResult(preview)
      return preview
    } catch (caught) {
      setResult(null)
      setError(caught instanceof Error ? caught : new Error('처리하지 못했습니다.'))
      return null
    } finally {
      setBusy(false)
    }
  }

  async function save() {
    setBusy(true)
    setError(null)
    try {
      const stored = await processingApi.save({
        test_run_id: testRunId,
        source_curve_key: curveKey,
        steps,
        recipe_key: fromRecipe?.key ?? null,
      })
      setSaved(stored)
      // **저장 확인이 가려지지 않게** — 「불러왔습니다」 같은 앞 안내가 남아 있으면 그것이
      // 저장 확인 자리를 차지해, 저장이 됐는지 몰라 한 번 더 눌렀다(이슈 #2, 같은 결과 둘).
      setNotice(null)
      onSaved?.()
    } catch (caught) {
      setError(caught instanceof Error ? caught : new Error('저장하지 못했습니다.'))
    } finally {
      setBusy(false)
    }
  }

  function update(index: number, options: Record<string, unknown>) {
    setSteps((current) =>
      current.map((step, at) => (at === index ? { ...step, options } : step))
    )
    // 고치는 중에는 짚어 둔 것을 거둔다 — 방금 채운 칸이 계속 붉으면 고쳐도
    // 안 고쳐진 것처럼 보인다. 다시 누르면 다시 본다.
    setAttempted(false)
    // 옵션을 바꾸면 앞의 결과는 더 이상 그 옵션의 결과가 아니다. 남겨 두면
    // 사람이 바뀐 값의 결과라고 읽는다.
    setResult(null)
    setSaved(null)
  }

  /**
   * 순서도에서 켜고 끈다.
   *
   * **끝에 붙이지 않는다.** 탄성계수를 나중에 켰을 때 항복강도 뒤로 가면
   * `@youngs_modulus` 가 안 풀린다 — 자리는 계산이 선언한 `order` 가 안다.
   */
  function toggle(pluginId: string) {
    setResult(null)
    setSaved(null)
    setSteps((current) => {
      if (current.some((step) => step.plugin === pluginId)) {
        return current.filter((step) => step.plugin !== pluginId)
      }
      return withStep(current, pluginId, byId, defaults)
    })
  }

  /** 아직 안 켠 단계를 켜면 돌 수 있는가. 못 돌면 그 이유를 미리 보여 준다. */
  function ifAdded(pluginId: string): Blocker[] {
    const at = insertionIndex(steps, pluginId, byId)
    const next = [
      ...steps.slice(0, at),
      { plugin: pluginId, options: defaults(byId.get(pluginId)) },
      ...steps.slice(at),
    ]
    return blockersAt(next[at], at, next, sourceColumns, byId)
  }

  function move(index: number, delta: number) {
    const target = index + delta
    if (target < 0 || target >= steps.length) return
    setSteps((current) => {
      const next = [...current]
      ;[next[index], next[target]] = [next[target], next[index]]
      return next
    })
    setResult(null)
  }

  /**
   * **각 단계가 시작될 때 프레임에 있는 열.** 돌려 보기 전에도 안다.
   *
   * 전에는 `result ? result.columns : sourceColumns` 였다. 장비가 준 것은
   * 변위·하중·폭뿐이라, 한 번 돌려 보기 전에는 인장강도 단계의 '변형률 열'
   * 목록이 비어 있었다 — **돌려 보려면 골라야 하고 고르려면 돌려 봐야 하는**
   * 자리였다. 이제 계산이 선언한 `makes_columns` 를 접어서 계산한다.
   */
  const columnsFor = (index: number) => columnsAt(steps, index, sourceColumns, byId)

  /**
   * 이 단계 **앞의 단계들이 내는 값** — 숫자 칸에 「자동 연결」 로 잇는다(2026-10-03, 이슈 #2).
   *
   * 서버는 `@proof_strain` 같은 표기를 어느 칸에서든 앞 단계의 값으로 바꾼다. 그런데 화면은
   * 시편 치수만 후보로 내서, 「구간 자르기 시작을 항복 변형률로」 를 화면에서 고를 길이 없었다 —
   * `@proof_strain` 을 손으로 치면 숫자 칸이라 이전 숫자로 되돌아갔다. 지금 값은 돌려 본
   * 결과에서 읽는다(돌려 보기 전에는 모른다).
   */
  const madeBefore = (index: number): LinkCandidate[] =>
    steps.slice(0, index).flatMap((one) => {
      const plugin = byId.get(one.plugin)
      return (plugin?.makes_values ?? []).map((item) => {
        const now = result?.scalars.find((scalar) => scalar.key === item.key)
        return {
          key: item.key,
          label: item.label,
          si_unit: item.si_unit,
          dimension: now?.dimension ?? null,
          value: now ? now.value : null,
          madeBy: plugin?.label ?? one.plugin,
        }
      })
    })

  /** 지금 구성에서 못 도는 단계와 그 이유. **막지 않고 말한다.** */
  const stepBlockers = useMemo(
    () => steps.map((step, index) => blockersAt(step, index, steps, sourceColumns, byId)),
    [steps, sourceColumns, byId]
  )
  /**
   * 못 돌 것 같은 단계들. **막는 데 쓰지 않는다.**
   *
   * 전에는 이걸로 '돌려 보기' 를 잠갔다. 그런데 **회색 버튼은 이유를 말할
   * 자리가 없다** — 무엇을 고쳐야 하는지 모른 채로 멈춘다. 게다가 이 판정은
   * 계산이 선언한 것에 기댄 추론이라, 선언이 실제와 어긋나면 사람을 가둔다.
   *
   * 그래서 지금은 **누르게 두고, 누르면 어디가 부족한지 가리킨다.** 서버에도
   * 그대로 보낸다 — 우리 추론이 틀렸으면 그냥 돌아가는 것이 맞다.
   */
  const troubled = useMemo(
    () =>
      stepBlockers
        .map((list, index) => ({ index, list }))
        .filter((item) => item.list.length > 0),
    [stepBlockers]
  )
  const scrambled = useMemo(() => outOfOrder(steps, byId), [steps, byId])

  /** 순서도의 줄. 켠 것은 도는 순서대로, 안 켠 것은 켜면 들어갈 자리에. */
  const rows = useMemo(() => flowRows(steps, byId, available), [steps, byId, available])

  /** 지금 구성이 쓰는 이름 전부 — 원본 채널과 각 단계가 만드는 열·값. */
  const vocabulary = useMemo(() => {
    const known = new Map(sourceChannels.map((item) => [item.key, item]))
    const source = sourceColumns.map(
      (key) => known.get(key) ?? { key, label: key, si_unit: '1' }
    )
    return vocabularyOf(steps, source, byId)
  }, [steps, sourceColumns, sourceChannels, byId])

  /**
   * 열 이름 → 그 이름의 뜻. **고르는 자리에서 바로 읽게 한다.**
   *
   * 뜻이 필요한 순간은 목록을 여는 때가 아니라 **열을 고르는 그 순간**이다.
   * 그때 시선은 화면 가운데에 있지 오른쪽 끝에 있지 않다.
   */
  const columnInfo = useMemo(
    () => new Map(vocabulary.columns.map((item) => [item.key, item])),
    [vocabulary]
  )

  /**
   * 표준 단계 중 **빠진 것만** 뒤에 붙인다.
   *
   * 통째로 갈아 끼우지 않는다 — 사람이 손댄 옵션(적합 구간·오프셋)을 말없이
   * 되돌리면, 그 사람은 자기가 정한 값이 사라진 것을 나중에 결과에서 안다.
   *
   * 순서는 `standard.ts` 가 정한 대로 붙는다. 자리가 어긋나면 아래 「권장
   * 순서와 다릅니다」 가 짚어 주고, 그때 옮기는 것은 사람이 한다.
   */
  function fillStandard() {
    setSteps((current) => [
      ...current,
      ...missingStandard(current.map((step) => step.plugin)),
    ])
    setResult(null)
    setAttempted(false)
  }

  /** 지금 구성으로 못 하게 되는 일. 인장에만 뜻이 있다. */
  const gaps = useMemo(
    // **단계 그대로 넘긴다.** 이름만 넘기면 축을 못 가려, 공칭 축 재샘플
    // 하나로 진소성 축까지 「있다」 가 된다.
    () => (testTypeKey === 'tensile' ? missingSteps(steps) : []),
    [testTypeKey, steps]
  )

  /** 축과 점을 **같은 단위로** 맞춘다. 하나만 바꾸면 1000배 어긋난 그림이 된다. */
  const shownPoints = useMemo<[number, number][]>(
    () =>
      (result?.points ?? []).map(([x, y]) => [
        toDisplay(x, result?.units[axes.x]),
        toDisplay(y, result?.units[axes.y]),
      ]),
    [result, axes.x, axes.y]
  )

  /**
   * 겹쳐 그릴 단계들. **갈아 끼우는 것과 겹치는 것은 다르다** — 앞을 자르고 나면
   * 그림이 남은 구간에 맞춰 다시 스케일돼서, 나란히 놓기 전에는 무엇이 얼마나
   * 잘렸는지 볼 수가 없다(실사용 2026-09-10).
   *
   * 색을 돌려 가며 준다. 같은 색으로 깔면 「자르기 전」 과 「자른 뒤」 를 그림에서
   * 구별할 수 없고, 그러면 겹쳐 놓은 뜻이 없다.
   */
  const compareLines = useMemo(
    () =>
      (result?.stage_points ?? [])
        .filter((one) => compared.includes(one.index) && one.points.length > 0)
        .map((one, order) => ({
          label: `${one.index + 1}. ${one.label}`,
          tone: STAGE_TONES[order % STAGE_TONES.length],
          points: one.points.map(
            ([x, y]) =>
              [toDisplay(x, result?.units[axes.x]), toDisplay(y, result?.units[axes.y])] as [
                number,
                number,
              ]
          ),
        })),
    [result, compared, axes.x, axes.y]
  )

  /**
   * 이 축이 **몇 단계에서 생겼나.** 진소성변형률은 변환 단계에서 생기므로 그 앞
   * 단계에는 아예 없다.
   *
   * 없는 것을 조용히 빼면 「켰는데 아무것도 안 나오네」 가 되고, 더 나쁘게는
   * 「원본이 처리 결과와 똑같구나」 로 읽힌다. 그래서 **어디서 생겼는지** 를 말한다.
   */
  const axisBornAt = useMemo(() => {
    const rows = result?.stage_points ?? []
    const first = rows.findIndex((one) => one.points.length > 0)
    return first > 0 ? rows[first] : null
  }, [result])

  return (
    <section className="mb-8">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <h2 className="font-medium">처리</h2>
        <span className="text-muted-foreground text-xs">
          장비가 준 것은 변위·하중입니다. 물성이 되려면 변환이 필요합니다.
        </span>
        <div className="ml-auto flex gap-2">
          {(recipes.data?.length ?? 0) > 0 && (
            /* **드롭다운으로는 못 버틴다.** 레시피는 부서마다·규격마다 쌓이고,
               스무 개만 넘어가도 이름만 늘어놓은 목록에서는 못 찾는다. */
            <RecipePicker
              recipes={recipes.data ?? []}
              action
              className="h-8 w-44 text-sm"
              placeholder="레시피 불러오기"
              ariaLabel="레시피 불러오기"
              onSelect={(recipe) => {
                setSteps((recipe.steps as unknown as RecipeStep[]).map((s) => ({ ...s })))
                setFromRecipe({ key: recipe.key, label: recipe.label })
                setFromStandard(null)
                setResult(null)
                setSaved(null)
                setNotice(`'${recipe.label}' 을 불러왔습니다. 돌려 보고 저장하세요.`)
              }}
            />
          )}
          {/* **잠그지 않는다.** 회색 버튼은 무엇을 고쳐야 하는지 말할 자리가
              없다 — 누르면 부족한 곳을 짚는다. */}
          <Button size="sm" variant="outline" onClick={run} disabled={busy}>
            <Play className="size-3.5" />
            미리보기
          </Button>
          {/* **실패한 단계가 있어도 나온 값은 저장한다**(2026-10-22) — 부분 결과로 남고 실패가
              함께 기록된다. 전에는 저장을 막아 멀쩡한 인장강도까지 잃었다(v1.285.0 보고). 나온
              값이 하나도 없으면 서버가 거절하므로 처음부터 잠근다 — 눌러 놓고 거절당하는 것은
              「고장」 으로 읽힌다. */}
          <Button
            size="sm"
            onClick={save}
            // **저장했으면 잠근다** — 같은 단계로 한 번 더 누르면 같은 결과가 둘 생긴다(이슈 #2).
            // 단계를 고치거나 다시 돌리면 풀린다.
            disabled={
              busy ||
              !result ||
              (Boolean(result.problem) && result.scalars.length === 0) ||
              saved !== null
            }
            title={
              result?.problem
                ? result.scalars.length === 0
                  ? '나온 값이 없어 저장할 수 없습니다 — 실패한 단계를 고쳐 주세요.'
                  : '부분 결과로 저장됩니다 — 실패한 단계가 결과에 함께 남습니다.'
                : saved
                  ? '이 단계의 결과는 저장했습니다 — 단계를 고치거나 다시 돌리면 다시 저장할 수 있습니다.'
                  : undefined
            }
          >
            <Save className="size-3.5" />
            {saved ? '저장됨' : '결과 저장'}
          </Button>
          {/* **레시피가 없으면 배치를 걸 수 없다.** 한 건으로 단계를 맞춘 뒤
              나머지 20건에 같은 것을 거는 것이 실제 작업 흐름인데, 그 '같은 것'
              에 이름을 붙일 자리가 여기 말고 없었다 — 레시피 테이블은 있는데
              화면에서 만들 길이 없었다. */}
          {/* **레시피 없이도 배치를 건다.** 레시피 저장이 부서 관리자만 되던 때(ADR 0035
              이전) 그것을 요구하는 동안 관리자가 아닌 사람은 배치를 아예 못
              썼다 — 실측(2026-09-11): 채택된 결과 52건 중 49건이 레시피 없이
              나왔고, 그 49건은 전부 한 건씩 손으로 돌린 것이다. 지금은 소속 부서가
              있는 누구나 레시피를 저장하고, 모든 부서의 레시피를 불러 쓴다. */}
          <Button
            size="sm"
            variant="outline"
            onClick={() => setBatching(true)}
            disabled={busy || !steps.length}
            title="같은 재료·같은 시험법의 다른 시험에 이 단계를 그대로 겁니다"
          >
            <Layers className="size-3.5" />이 단계 그대로 여러 건에
          </Button>
          {managedWorkspaces.length > 0 && (
            <Button
              size="sm"
              variant="outline"
              onClick={() => setSavingRecipe(true)}
              disabled={busy || !steps.length}
            >
              <BookMarked className="size-3.5" />
              레시피로 저장
            </Button>
          )}
        </div>
      </div>

      <ErrorNotice error={catalog.error ?? error} className="mb-3" />

      {/* **이 시험이 무엇을 갖고 도는지 보인다.**
       *
       * 실사용에서 나왔다 — *"시험에서 나온 두께 같은 값은 처리에서 어디서 보고
       * 써? 안 보이는데?"*. 값은 서버가 이미 보내고 있었지만(`/processing/inputs`)
       * **이어 붙인 칸 안에서만** 보였다. 인장 표준 레시피가 잇는 것은 단면적과
       * 게이지라, 두께·폭은 어디에도 안 떴다.
       *
       * 출처를 함께 적는다. 치수는 세 곳에 살 수 있으므로(이 시험이 잰 값 ·
       * 시편에 적힌 값 · 규격 공칭) 어느 것을 썼는지 안 보이면 사람이 "어느 게
       * 맞느냐" 에 답할 수 없다. */}
      {given.data && given.data.length > 0 && (
        <div className="mb-3 space-y-2 rounded-md border px-3 py-2">
          {/* **선언한 곳이 다르면 나눠 보인다.** 치수는 시편 규격이, 조건은
              시험 종류가 선언한다 — 한 줄에 섞으면 사람은 둘을 같은 자리에서
              정하는 줄 안다(실사용에서 나왔다). */}
          {(
            [
              ['시편 치수', '시편 규격이 정한 칸', (one: ProcessingScalar) => !one.key.startsWith('condition_')],
              ['시험 조건', '시험 종류가 정한 칸', (one: ProcessingScalar) => one.key.startsWith('condition_')],
            ] as const
          ).map(([title, whose, keep]) => {
            const rows = (given.data ?? []).filter(keep)
            if (rows.length === 0) return null
            return (
              <div key={title}>
                <p className="text-muted-foreground mb-1 text-xs">
                  {title} <span className="opacity-70">— {whose}</span>
                </p>
                <div className="flex flex-wrap gap-x-4 gap-y-1.5">
                  {rows.map((item) => (
                    <span key={item.key} className="text-sm">
                      <span className="text-muted-foreground text-xs">{item.label}</span>{' '}
                      <b className="font-mono">
                        {formatScalar(item.value, item.si_unit, item.dimension)}
                      </b>
                      {item.source && SOURCE_LABEL[item.source] && (
                        <span
                          className={`ml-1 text-xs ${
                            item.source === 'run' ? 'text-foreground' : 'text-muted-foreground'
                          }`}
                          title={SOURCE_HELP[item.source]}
                        >
                          ({SOURCE_LABEL[item.source]})
                        </span>
                      )}
                    </span>
                  ))}
                </div>
              </div>
            )
          })}
        </div>
      )}

      {/* **막다른 길을 만들지 않는다.** 일괄 등록으로 만든 시편은 치수가 비어
          있는 것이 정상이라 이 실패는 자주 난다. 서버 메시지는 "시편 기록을
          확인하세요" 인데, 이 화면에서 갈 곳이 없으면 사람은 멈춘다. */}
      {error && /specimen_/.test(error.message) && (
        <div className="mb-3 rounded-md border border-amber-500/40 bg-amber-500/5 p-3 text-xs">
          <p>
            <b>시편 치수가 모자랍니다.</b> 0 이나 기본값으로 채우지 않는 이유는,
            단면적이 틀리면 응력 자릿수가 통째로 어긋나는데 숫자는 그럴듯해
            보이기 때문입니다.
          </p>
          {/* **장비가 이미 준 값이 있으면 그걸 쓴다.** 파일에 폭·두께가 들어
              있는데 사람이 다시 재어 넣게 하는 것은 일이다. */}
          {fillable.length > 0 && (
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <span>이 파일이 준 값:</span>
              {fillable.map((item) => (
                <Badge key={item.field} variant="outline" className="font-mono text-xs">
                  {item.label}
                  {/* **파일 항목 이름이 곧 규격 기호다** — Zwick 은 두께를 `a0`,
                      직경을 `d0` 로 적는다. 무엇을 보고 이었는지 보여 준다. */}
                  {item.symbol && <span className="ml-1 opacity-60">{item.symbol}</span>}{' '}
                  {formatScalar(item.value_m ?? 0, 'm')}
                </Badge>
              ))}
              <Button size="sm" variant="outline" className="h-7 text-xs" onClick={fill}>
                시편에 반영
              </Button>
            </div>
          )}
          {/* **파일에 없는 것은 없다고 말한다.** 게이지 길이는 시험기 설정값이라
              적히지 않는 것이 보통인데, 그 말을 안 하면 사람은 '반영' 을 누르고
              아무 일도 안 일어나는 것을 보게 된다. */}
          {/* 이름 뒤에 조사를 붙이지 않는다 — '게이지 길이 은' 이 된다. 한국어
              조사는 앞말의 받침을 봐야 해서, 이름이 바뀔 때마다 틀린다. */}
          {byHand.length > 0 && (
            <p className="mt-2">
              이 파일에 없는 것: <b>{byHand.map((item) => item.label).join(', ')}</b>{' '}
              — 시험기 설정값이라 사람이 넣어야 합니다. 재료 상세의 시편 기록에
              넣거나, 아래 칸의 <b>직접 입력</b>으로 이번만 쓰세요.
            </p>
          )}
        </div>
      )}

      {batching && (
        <BatchFromSteps
          testRunId={testRunId}
          testTypeKey={testTypeKey}
          materialId={materialId}
          steps={steps}
          onClose={() => setBatching(false)}
          onDone={() =>
            setNotice(
              '여러 건에 같은 단계를 걸었습니다 — 각 시험의 「결과」 탭에서 확인하세요.'
            )
          }
        />
      )}

      {savingRecipe && (
        <SaveRecipeDialog
          steps={steps}
          testTypeKey={testTypeKey}
          workspaces={managedWorkspaces}
          onClose={() => setSavingRecipe(false)}
          onSaved={(label) => {
            setSavingRecipe(false)
            recipes.reload()
            setNotice(
              `레시피 '${label}' 로 저장했습니다 — 시험 목록에서 여러 건에 걸 수 있고, ` +
                `여기서 '레시피 불러오기' 로 다시 꺼낼 수 있습니다.`
            )
          }}
        />
      )}

      {/* **눌렀는데 못 돌 때, 어디를 고쳐야 하는지 여기서 짚는다.**
          전에는 버튼이 그냥 회색이었다 — 회색은 이유를 말할 자리가 없다. */}
      {attempted && troubled.length > 0 && (
        <div className="border-destructive/40 bg-destructive/5 mb-3 rounded-md border p-3 text-sm">
          <p className="mb-1.5">
            <b>아직 못 도는 단계가 {troubled.length}개 있습니다.</b> 서버에도 보냈으니
            그대로 돌아갈 수도 있습니다 — 아래가 화면이 짚은 곳입니다.
          </p>
          <ul className="space-y-1">
            {troubled.map(({ index, list }) => (
              <li key={index} className="flex flex-wrap items-baseline gap-x-1.5">
                <button
                  type="button"
                  className="underline underline-offset-2"
                  onClick={() => {
                    document
                      .getElementById(`step-${index}`)
                      ?.scrollIntoView({ behavior: 'smooth', block: 'center' })
                  }}
                >
                  {index + 1}단계 {byId.get(steps[index].plugin)?.label ?? steps[index].plugin}
                </button>
                <span className="text-muted-foreground text-xs">
                  {list.map((item) => item.reason).join(' ')}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {attempted && !steps.length && (
        <div className="border-destructive/40 bg-destructive/5 mb-3 rounded-md border p-3 text-sm">
          <b>켠 단계가 없습니다.</b> 왼쪽 순서도에서 「공칭 응력-변형률」부터 켜세요 —
          장비가 준 것은 변위·하중이라 그 단계가 응력·변형률을 만듭니다.
        </div>
      )}

      {fromStandard && (
        <p className="text-muted-foreground mb-3 text-xs" role="note">
          시편 규격 <b className="text-foreground">{fromStandard.standard}</b> 기준으로
          채웠습니다 — {fromStandard.filled.join(' · ')}. 바꿔도 됩니다.
        </p>
      )}

      {(saved || notice) && (
        <div
          className="mb-3 rounded-md border border-emerald-500/40 bg-emerald-500/5 p-3 text-sm"
          role="status"
        >
          {/* **저장 확인이 먼저다.** 앞 안내가 이 자리를 차지하면 저장이 됐는지 몰라 한 번
              더 누른다(이슈 #2 — 같은 결과가 둘 생겼다). */}
          {saved ? (
            <>
              결과를 저장했습니다
              {saved.recipe_key
                ? ` — 레시피 「${saved.recipe_label}」 그대로입니다`
                : saved.recipe_label
                  ? ` — 「${saved.recipe_label}」: 불러온 레시피에서 단계를 고쳐, 그 레시피의 결과로는 세지 않습니다`
                  : ''}
              . <b>저장된 결과는 바뀌지 않습니다</b> — 단계를 고쳐 다시 저장하면 새 결과가
              생기고, 예전 결과는 그때의 단계를 그대로 갖고 있습니다. <b>결과</b> 탭에서
              채택하면 이 시험의 물성이 됩니다.
            </>
          ) : (
            notice
          )}
        </div>
      )}

      {/* **순서도와 단계가 한 칸이다.** 나눠 두면 같은 목록이 두 칸에 있게
          되고, 가운데만 세로로 길어져 곡선 쪽이 텅 빈다. */}
      {/* **4 대 6 이다. 고정폭이 아니다.**
          전에는 왼쪽이 `minmax(0,26rem)` 이었는데, `minmax` 의 아래끝이 0 이라
          **26rem 은 상한일 뿐 하한이 아니었다** — 변수 목록을 펴거나 창이 좁으면
          왼쪽이 먼저 쪼그라들었고, 단계 이름이 한 글자씩 끊겨 세로로 섰다
          (실측 2026-08-28). 비율로 두면 좁아져도 같은 몫을 지킨다.
          `minmax(0,…)` 는 그대로 둔다 — 없으면 내용이 칸을 밀어 가로 스크롤이 난다. */}
      {/* 시험 상세가 이미 한 열을 먹으므로 여기도 `2xl` 부터 갈린다 —
          `lg` 에서 나누면 순서도와 곡선이 둘 다 못 쓸 폭이 된다. */}
      <div className="grid gap-4 2xl:grid-cols-[minmax(0,4fr)_minmax(0,6fr)]">
        {/* **순서도가 길어져도 곡선과 위 단추가 안 밀린다.**
            전에는 페이지 전체가 늘어나서, 단계를 스무 개쯤 켜면 그래프를 보려고
            위로 다시 굴려야 했다 — 고치는 자리와 결과를 보는 자리가 한 화면에
            있어야 「고쳐 보고 다시 본다」가 된다.
            좁은 화면(lg 미만)에서는 한 칸으로 쌓이므로 그대로 둔다. */}
        <div className="flex flex-col gap-2 2xl:sticky 2xl:top-28 2xl:max-h-[calc(100vh-10rem)]">
          {/* **막지 않는다. 미리 말할 뿐이다.** 공칭까지만 필요한 작업도 정상이다.
              다만 그 사실을 CAE 카드 탭에서 알게 되면 20건을 다시 처리해야 한다 —
              결과는 불변이라 열을 나중에 덧붙일 수 없다. */}
          {/* **비어 있으면 채워 주는 편이 낫다.** 빈 목록에서 시작하면 사람들은
              필요한 것만 골라 담고 대개 「공칭 → 정렬 → 강도」 셋에서 멈추는데,
              그 구성은 화면에서 잘 돌아 보이면서 카드도 대표 곡선도 못 만든다. */}
          {steps.length === 0 && testTypeKey === 'tensile' && (
            <div className="rounded-md border p-2.5 text-xs">
              <p className="mb-1.5">
                인장시험의 <b>표준 단계</b>를 한 번에 넣을 수 있습니다 — 넣고 나서 고치면
                됩니다.
              </p>
              <Button size="sm" variant="secondary" className="h-7 text-xs" onClick={fillStandard}>
                <Plus className="size-3.5" />표준 인장 처리 반영
              </Button>
            </div>
          )}

          {steps.length > 0 && gaps.length > 0 && (
            <div className="rounded-md border border-amber-500/40 bg-amber-500/5 p-2.5 text-xs">
              <p className="mb-1 font-medium">이 단계 구성으로는 나중에 할 수 없는 것</p>
              <ul className="space-y-1">
                {gaps.map((gap) => (
                  <li key={gap.plugin} className="text-muted-foreground">
                    <b>{gap.label}</b> 단계가 없습니다 — {gap.lost}.
                  </li>
                ))}
              </ul>
              {/* **말하는 것과 넣어 주는 것은 다르다.** 무엇을 어느 자리에 어떤
                  옵션으로 넣어야 하는지가 또 하나의 문제여서, 알고도 못 하는
                  사람이 있었다. */}
              <Button
                size="sm"
                variant="secondary"
                className="mt-2 h-7 text-xs"
                onClick={fillStandard}
              >
                <Plus className="size-3.5" />빠진 표준 단계 입력
              </Button>
            </div>
          )}

          <div className="flex min-h-0 flex-1 flex-col divide-y overflow-hidden rounded-md border">
            {/* 머리글은 붙박이다 — 「모두 펴기」가 목록과 함께 사라지면
                스무 줄을 굴려 내려가서 눌러야 한다. */}
            <div className="bg-muted/40 flex shrink-0 items-center gap-2 px-2 py-1">
              <p className="text-muted-foreground text-xs">
                위에서 아래로 흐릅니다. <b>켠 것만 돕니다.</b>
              </p>
              {steps.length > 0 && (
                <Button
                  size="sm"
                  variant="ghost"
                  className="ml-auto h-6 text-xs"
                  onClick={() =>
                    setOpen((current) =>
                      current.size === steps.length
                        ? new Set()
                        : new Set(steps.map((_, index) => index))
                    )
                  }
                >
                  {open.size === steps.length ? '모두 접기' : '모두 펼치기'}
                </Button>
              )}
            </div>

            <div className="min-h-0 flex-1 divide-y overflow-y-auto">
            {rows.map((row) => {
              if (row.kind === 'available') {
                const blockers = ifAdded(row.plugin.id)
                const needsFirst = blockers.filter((item) => item.fixedBy)
                const locked = needsFirst.length > 0
                return (
                  <button
                    key={`off-${row.plugin.id}`}
                    type="button"
                    disabled={locked}
                    aria-pressed={false}
                    onClick={() => toggle(row.plugin.id)}
                    className={`flex w-full items-start gap-2 px-2 py-1.5 text-left ${
                      locked ? 'cursor-not-allowed opacity-45' : 'hover:bg-accent/50'
                    }`}
                  >
                    {locked ? (
                      <Lock className="mt-0.5 size-4 shrink-0" />
                    ) : (
                      <Circle className="text-muted-foreground mt-0.5 size-4 shrink-0" />
                    )}
                    <span className="min-w-0 flex-1">
                      <span className="text-muted-foreground text-sm">{row.plugin.label}</span>
                      {locked && (
                        <span className="text-muted-foreground mt-0.5 block text-xs">
                          {needsFirst[0].reason}
                        </span>
                      )}
                    </span>
                  </button>
                )
              }

              const { step, index, plugin } = row
              // **단계 번호로 찾는다** — 실패해 건너뛴 단계가 있으면 목록의 차례와 번호가 다르다.
              const stage = result?.stages.find((one) => one.index === index)
              const failed = result?.failures?.find((one) => one.index === index)
              const trouble = stepBlockers[index] ?? []
              const isOpen = open.has(index)
              const summary = stepSummary(step, byId, inputs)
              return (
                /* **덜 채운 단계는 늘 붉다.** 돌려 보기를 누를 때까지
                   기다리면, 스무 줄을 다 훑고 나서야 어디가 빈지 안다. */
                <div
                  key={`${step.plugin}-${index}`}
                  id={`step-${index}`}
                  className={
                    trouble.length
                      ? `border-destructive border-l-2 ${attempted ? 'bg-destructive/5' : ''}`
                      : ''
                  }
                >
                  <div className="flex items-center gap-2 px-2 py-1.5">
                    <button
                      type="button"
                      aria-pressed
                      aria-label={`${plugin?.label ?? step.plugin} 비활성화`}
                      onClick={() => toggle(step.plugin)}
                      className="shrink-0"
                    >
                      <CircleCheck className="text-primary size-4" />
                    </button>
                    <button
                      type="button"
                      aria-expanded={isOpen}
                      onClick={() => toggleOpen(index)}
                      className="flex min-w-0 flex-1 items-start gap-2 text-left"
                    >
                      <span className="text-muted-foreground mt-0.5 w-3 shrink-0 text-xs tabular-nums">
                        {index + 1}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="flex items-center gap-1.5">
                          <span className="truncate text-sm font-medium">
                            {plugin?.label ?? step.plugin}
                          </span>
                          {trouble.length > 0 && (
                            <Badge variant="destructive" className="shrink-0 text-xs">
                              덜 채움
                            </Badge>
                          )}
                          {!plugin && (
                            <Badge variant="destructive" className="shrink-0 text-xs">
                              등록되지 않음
                            </Badge>
                          )}
                        </span>
                        {/* **접힌 줄이 무엇으로 설정됐는지 말한다.** 안 그러면
                            확인하려고 하나하나 열어 봐야 한다. */}
                        {!isOpen &&
                          (trouble.length > 0 ? (
                            /* 빈 줄 대신 **무엇이 없는지**를 적는다. 붉기만 하면
                               열어 봐야 안다. */
                            <span className="text-destructive block truncate text-xs">
                              {trouble[0].reason}
                            </span>
                          ) : (
                            summary && (
                              <span className="text-muted-foreground block truncate text-xs">
                                {summary}
                              </span>
                            )
                          ))}
                      </span>
                      <ChevronDown
                        className={`text-muted-foreground mt-0.5 size-3.5 shrink-0 transition-transform ${
                          isOpen ? 'rotate-180' : ''
                        }`}
                      />
                    </button>
                  </div>

                  {/* **한 번에 하나만 펴진다.** 여섯 단계의 입력칸이 동시에 쌓이면
                      스무 개가 넘고, 그러면 아무것도 안 보인다. */}
                  {isOpen && (
                    <div className="space-y-2 border-t px-2 py-2">
                      {trouble.length > 0 && (
                        <ul className="border-destructive/40 bg-destructive/5 space-y-0.5 rounded-md border p-2 text-xs">
                          {trouble.map((item) => (
                            <li key={item.reason}>
                              {item.reason}
                              {item.fixedBy && (
                                <>
                                  {' '}
                                  <b>{byId.get(item.fixedBy)?.label ?? item.fixedBy}</b> 단계를
                                  먼저 켜세요.
                                </>
                              )}
                            </li>
                          ))}
                        </ul>
                      )}

                      {/* **단계와 단계 사이로 무엇이 흘러가는가.**
                          장비는 변위·하중만 준다 — 응력도 변형률도 탄성계수도
                          앞 단계가 만든다. 그것이 안 보이면 순서를 왜 이렇게
                          두는지 알 수 없고, 한 단계를 끄면 무엇이 끊어지는지도
                          모른다. 고치는 칸보다 먼저 둔다. */}
                      <StepCarry
                        io={stepIO(
                          step,
                          index,
                          steps,
                          sourceColumns,
                          byId,
                          inputs,
                          columnInfo
                        )}
                      />

                      {(plugin?.params ?? []).map((param) => (
                        <ParamField
                          key={param.name}
                          param={param}
                          value={step.options[param.name]}
                          columns={columnsFor(index)}
                          columnInfo={columnInfo}
                          inputs={inputs}
                          made={madeBefore(index)}
                          catalog={byId}
                          options={step.options}
                          /* **안 쓰는 칸은 잠근다.** 탄성계수를 구간으로 재는데
                             '직접 입력' 이 살아 있으면, 거기 넣은 숫자가 무시된다는
                             것을 알 방법이 없다 — 값을 넣었는데 아무 일도 안
                             일어나는 것이 가장 나쁘다. 지우지 않고 잠그는 이유는
                             그 칸이 있다는 것 자체가 정보이기 때문이다. */
                          disabled={!isUsed(param, step.options)}
                          onChange={(value) =>
                            update(index, { ...step.options, [param.name]: value })
                          }
                        />
                      ))}

                      {/* **근거는 접어 두되 버리지 않는다.** 값 옆에 없으면 반년 뒤
                          그 값을 설명할 수 없다. */}
                      {stage && stage.notes.length > 0 && (
                        <ul className="text-muted-foreground space-y-1 text-xs">
                          {stage.notes.map((note) => (
                            <li key={note} className="border-l-2 pl-2">
                              {note}
                            </li>
                          ))}
                        </ul>
                      )}
                      {/* **경고는 노트와 따로** — 저장하면 결과에 남고 채택할 때 확인을 받는다. */}
                      {stage?.warnings?.map((warning) => (
                        <p
                          key={warning}
                          className="border-l-2 border-amber-500 pl-2 text-xs text-amber-800 dark:text-amber-300"
                        >
                          {warning}
                        </p>
                      ))}
                      {failed && (
                        <p className="border-destructive text-destructive border-l-2 pl-2 text-xs">
                          {failed.stopped ? '여기서 멈췄습니다' : '이 단계만 건너뛰었습니다'} —{' '}
                          {failed.message}
                        </p>
                      )}

                      <div className="flex gap-0.5 pt-1">
                        <Button
                          size="sm"
                          variant="ghost"
                          className="h-7 text-xs"
                          onClick={() => move(index, -1)}
                          disabled={index === 0}
                        >
                          <ChevronUp className="size-3.5" />
                          위로
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          className="h-7 text-xs"
                          onClick={() => move(index, 1)}
                          disabled={index === steps.length - 1}
                        >
                          <ChevronDown className="size-3.5" />
                          아래로
                        </Button>
                        {/* 같은 단계를 두 번 쓰는 자리 — 구간을 두 번 자르거나
                            열 둘을 따로 평활하는 경우가 있다. */}
                        <Button
                          size="sm"
                          variant="ghost"
                          className="ml-auto h-7 text-xs"
                          onClick={() => {
                            setSteps((current) => [
                              ...current.slice(0, index + 1),
                              { plugin: step.plugin, options: { ...step.options } },
                              ...current.slice(index + 1),
                            ])
                            setResult(null)
                            setAttempted(false)
                          }}
                        >
                          <Plus className="size-3.5" />
                          한 번 더
                        </Button>
                      </div>
                    </div>
                  )}
                </div>
              )
            })}
            </div>
          </div>

          {/* 손으로 위아래로 옮기면 권장 순서와 어긋날 수 있다. 막지 않는다 —
              그렇게 해야 하는 경우가 있다(진소성변형률을 자른 뒤 다시 정렬). */}
          {scrambled && (
            <p className="text-muted-foreground text-xs">
              단계 순서를 손으로 바꿨습니다. 번호가 실제로 도는 순서입니다.
            </p>
          )}
        </div>

        {/* 좁은 화면에서는 한 칸이라 그림이 단계 밑으로 접힌다. */}
        <div>
          {result ? (
            <>
              <div className="mb-2 flex flex-wrap items-center gap-2">
                {(['x', 'y'] as const).map((axis) => (
                  <div key={axis} className="flex items-center gap-1">
                    <span className="text-muted-foreground text-xs">{axis}</span>
                    <Select
                      value={axes[axis]}
                      onValueChange={(value) => {
                        const next = { ...axes, [axis]: value }
                        setAxes(next)
                        void draw(next, stageShown)
                      }}
                    >
                      <SelectTrigger className="h-8 w-48" aria-label={`${axis}축`}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {result.columns.map((column) => (
                          <SelectItem key={column} value={column}>
                            {column}
                            {result.units[column] && result.units[column] !== '1'
                              ? ` (${result.units[column]})`
                              : ''}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                ))}
                {/* **어느 단계의 곡선인가.** 마지막만 보면 「왜 앞이
                    끊겼나」 를 알 수 없다 — 어느 단계에서 모양이 바뀌었는지는
                    그 단계를 그려 봐야 안다. */}
                <div className="flex items-center gap-1">
                  <span className="text-muted-foreground text-xs">단계</span>
                  <Select
                    value={stageShown === null ? 'final' : String(stageShown)}
                    onValueChange={(value) => {
                      const next = value === 'final' ? null : Number(value)
                      setStageShown(next)
                      void draw(axes, next)
                    }}
                  >
                    <SelectTrigger className="h-8 w-56" aria-label="그릴 단계">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="final">마지막 (전부 지난 뒤)</SelectItem>
                      {result.stages.map((one) => (
                        <SelectItem key={one.index} value={String(one.index)}>
                          {one.index + 1}. {one.label} 뒤 · {one.row_count.toLocaleString('ko-KR')}행
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>

                <span className="text-muted-foreground ml-auto text-xs">
                  {result.source_row_count.toLocaleString('ko-KR')}행 →{' '}
                  {result.row_count.toLocaleString('ko-KR')}행
                </span>
              </div>

              {/* **겹쳐 보기.** 단계를 고르는 위 셀렉트는 그림을 *갈아 끼운다* —
                  앞을 자르고 나면 남은 구간에 맞춰 다시 스케일되므로, 무엇이
                  얼마나 잘렸는지는 나란히 놓아야 보인다. */}
              {(result.stage_points ?? []).length > 0 && (
                <div className="mb-2 flex flex-wrap items-center gap-1.5">
                  <span className="text-muted-foreground text-xs">겹쳐 보기</span>
                  {(result.stage_points ?? []).map((one) => {
                    const on = compared.includes(one.index)
                    const empty = one.points.length === 0
                    return (
                      <button
                        key={one.index}
                        type="button"
                        disabled={empty}
                        aria-pressed={on}
                        title={
                          empty
                            ? `이 단계에는 «${axes.x}» 나 «${axes.y}» 가 아직 없습니다.`
                            : undefined
                        }
                        onClick={() =>
                          setCompared((prev) =>
                            prev.includes(one.index)
                              ? prev.filter((index) => index !== one.index)
                              : [...prev, one.index]
                          )
                        }
                        className={`rounded-full border px-2 py-0.5 text-xs transition ${
                          empty
                            ? 'text-muted-foreground/50 cursor-not-allowed line-through'
                            : on
                              ? 'border-foreground/40 bg-foreground/10 font-medium'
                              : 'hover:bg-muted'
                        }`}
                      >
                        {one.index + 1}. {one.label}
                      </button>
                    )
                  })}
                  {compared.length > 0 && (
                    <button
                      type="button"
                      className="text-muted-foreground ml-1 text-xs underline"
                      onClick={() => setCompared([])}
                    >
                      모두 비활성화
                    </button>
                  )}
                </div>
              )}

              {/* **없는 것과 안 보이는 것을 구별한다.** 조용히 빼면 「켰는데 아무것도
                  안 나오네」 가 되고, 더 나쁘게는 「원본이 처리 결과와 똑같구나」 로
                  읽힌다. */}
              {axisBornAt && (
                <p className="text-muted-foreground mb-2 text-xs">
                  지금 축(<b>{axes.y}</b>)은 <b>{axisBornAt.index + 1}. {axisBornAt.label}</b> 에서
                  생겼습니다 — 그 앞 단계에는 없어서 겹쳐 볼 수 없습니다. 공칭 축으로 바꾸면
                  원본부터 견줄 수 있습니다.
                </p>
              )}

              {/* **멈췄어도 여기까지는 보여 준다.** 그 곡선이 없으면 사람은 단계를
                  하나씩 지워 가며 다시 돌려야 한다 — 실제로 그렇게 했다.
                  다만 「다 됐다」 로 읽히면 안 되므로 무엇이 멈췄는지 먼저 적는다. */}
              {result.problem && (
                <p className="mb-2 rounded-md border border-amber-500/50 bg-amber-500/10 px-2 py-1 text-xs">
                  <b>
                    {result.failures?.some((one) => one.stopped)
                      ? '여기까지만 돌았습니다.'
                      : '실패한 단계를 건너뛰었습니다.'}
                  </b>{' '}
                  {result.problem}
                  <br />
                  아래 값은 <b>나온 것만</b>입니다 — 저장하면 부분 결과로 남고 실패한 단계가 함께
                  기록됩니다.
                </p>
              )}
              <WarningList
                items={result.warnings ?? []}
                title="저장하면 결과에 남는 경고 — 채택할 때 확인"
                className="mb-2 text-xs"
              />

              {/* **중간을 보고 있다는 것을 말한다.** 안 적으면 그 그림을
                  최종 결과로 읽고, 「값이 왜 다르지」 로 이어진다. 서버가
                  되돌려 준 값을 쓴다 — 화면이 요청한 값을 믿으면 서버가
                  마지막으로 되돌렸을 때 그림이 거짓말을 한다. */}
              {result.stage_index !== null && result.stage_index !== undefined && (
                <p className="mb-2 rounded-md border border-sky-300 bg-sky-50 px-2 py-1 text-xs text-sky-900 dark:bg-sky-950 dark:text-sky-200">
                  <b>
                    {result.stage_index + 1}.{' '}
                    {
                      result.stages.find((one) => one.index === result.stage_index)?.label ??
                      steps[result.stage_index]?.plugin
                    }
                  </b>{' '}
                  까지만 돌린 곡선입니다 — 아래 요약값은 <b>전체를 돌린 것</b>입니다.
                </p>
              )}

              {/* **원본 탭과 같은 단위로 그린다.** 여기만 SI 그대로였다 —
                  같은 곡선이 '원본' 에서는 MPa, '처리' 에서는 Pa 로 보였다.
                  틀린 그림은 아니지만, 두 탭을 오가며 보는 사람은 축이 왜
                  1e8 이 됐는지 먼저 의심하게 된다. */}
              <CurveChart
                points={shownPoints}
                xLabel={axisLabel(axes.x, result.units[axes.x])}
                yLabel={axisLabel(axes.y, result.units[axes.y])}
                height={300}
                background={compareLines.length > 0 ? compareLines : undefined}
              />

              {/* **라벨이 짧고 값이 한 줄이다.** 2열이면 카드 하나가 570px 이
                  되는데(본문 1600px 의 오른쪽 칸), 「최대하중 변형률 / 0.148」
                  같은 내용에 그 폭은 빈 공간이다. 적합 화면의 파라미터 격자와
                  같은 단계를 쓴다. */}
              {result.scalars.length > 0 && (
                <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                  {result.scalars.map((scalar) => (
                    <div key={scalar.key} className="rounded-md border px-3 py-2">
                      <div className="text-muted-foreground text-xs">{scalar.label}</div>
                      <div className="font-mono text-sm">
                        {formatScalar(scalar.value, scalar.si_unit, scalar.dimension)}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </>
          ) : (
            <div className="text-muted-foreground rounded-md border py-16 text-center text-sm">
              <Play className="mx-auto mb-2 size-5 opacity-50" />
              아직 돌리지 않았습니다.
              <p className="mx-auto mt-2 max-w-sm text-xs">
                <b>미리보기</b>는 아무것도 저장하지 않습니다. 처리가 잘못되면 곡선이
                오류 없이 그럴듯한 다른 모양이 되는데, 저장한 뒤에는 찾기 어렵습니다.
              </p>
            </div>
          )}
        </div>

      </div>

      {/* **화면 오른쪽 끝에 붙는다.** 이 안(본문 폭 제한)에 두면 본문과
          함께 가운데로 딸려 들어가고 오른쪽 끝에는 여백만 남는다. */}
      {/* **여닫기는 상단 바가 한다.** 화면 오른쪽 끝의 흐린 세로 띠는 아무도
          못 봤다 — 껍데기를 여닫는 단추는 왼쪽 사이드바 토글과 같은 자리에 있다. */}
      <RightPanel label="변수 목록">
        <VariablesSidebar vocabulary={vocabulary} />
      </RightPanel>
    </section>
  )
}

/**
 * 변수 목록 — **이 이름이 무엇인지.**
 *
 * `strain_true_plastic` 만 화면에 뜨면 그게 무엇인지 코드를 읽어야 알게 되고,
 * 그러면 아무도 안 읽는다. 이름·뜻·저장 단위·누가 만드는지를 옆에 놓는다.
 *
 * **목록을 여기 적지 않는다.** 계산이 `Produced` 로 선언한 것을 그대로 보여
 * 준다 — 새 처리를 만들면 여기도 따라온다(D7).
 *
 * 지금 켠 단계가 만드는 것만 보인다. 안 켠 것까지 다 보이면 "있는데 왜 못
 * 고르지" 가 되고, 그건 순서도가 답할 질문이다.
 *
 * ## 창이 아니라 가장자리다
 *
 * 단계의 '변형률 열' 을 고르면서 그 이름의 뜻을 보는 일이다. 창이면 열었다 —
 * 확인하고 — 닫았다 — 고르고 — 다시 여는 것을 반복하게 된다.
 *
 * **여는 손잡이도 여기 있다.** 머리에 버튼을 두면 "저 버튼이 여는 것이 어느
 * 쪽인가" 를 한 번 더 생각해야 한다 — 접혔을 때 오른쪽 가장자리에 남는 띠가
 * 곧 그 자리다. 접어 두는 것이 기본이다: 늘 펴 두면 곡선이 그만큼 좁아지고,
 * 그건 이 화면을 넓힌 이유와 정면으로 부딪힌다.
 */
function VariablesSidebar({ vocabulary }: { vocabulary: ReturnType<typeof vocabularyOf> }) {
  const entry = (item: {
    key: string
    label: string
    si_unit: string
    help?: string | null
    madeBy?: string
  }) => (
    <li key={item.key} className="border-b px-2 py-1.5 last:border-b-0">
      <p className="font-mono text-xs break-all">{item.key}</p>
      <p className="text-sm">
        {item.label}
        {/* **표시 단위로 적는다.** 화면의 모든 값이 MPa·mm 로 보이는데 이
            목록만 저장 단위(Pa·m)를 적으면, 같은 것을 두 이름으로 부르게 된다. */}
        {display(item.si_unit).unit && (
          <span className="text-muted-foreground ml-1 text-xs">
            ({display(item.si_unit).unit})
          </span>
        )}
      </p>
      {item.help && <p className="text-muted-foreground mt-0.5 text-xs">{item.help}</p>}
      <p className="text-muted-foreground mt-0.5 text-xs italic">{item.madeBy ?? '장비 파일'}</p>
    </li>
  )

  return (
    /* **껍데기의 오른쪽 영역**에 산다. 본문과 따로 스크롤한다 — 단계 목록을
       내리면서 이름의 뜻을 보는 자리라, 같이 굴러가면 쓸 수 없다. */
    <aside className="flex h-full w-64 flex-col border-l">
      <div className="flex shrink-0 items-center border-b px-2 py-2">
        <h3 className="text-sm font-medium">변수 목록</h3>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto">

        <p className="text-muted-foreground px-2 py-1.5 text-xs">
          지금 켠 단계가 쓰고 만드는 이름입니다. <b>이름은 계산이 정합니다</b> — 파일이나
          사람이 정하지 않으므로, 다른 시험도 같은 이름이면 같은 뜻입니다.
        </p>

        <p className="bg-muted/50 border-y px-2 py-1 text-xs font-medium">
          열 <span className="text-muted-foreground font-normal">— 곡선의 세로줄</span>
        </p>
        <p className="text-muted-foreground px-2 py-1.5 text-xs">
          저장하면 이 열들이 <b>그대로 파일에 들어갑니다.</b> 결과는 불변이라 나중에 열을
          덧붙일 수 없습니다.
        </p>
        <ul>{vocabulary.columns.map(entry)}</ul>

        {vocabulary.values.length > 0 && (
          <>
            <p className="bg-muted/50 border-y px-2 py-1 text-xs font-medium">
              값 <span className="text-muted-foreground font-normal">— 곡선당 하나</span>
            </p>
            <p className="text-muted-foreground px-2 py-1.5 text-xs">
              뒤 단계가 <code>@이름</code> 으로 가져다 씁니다 — 사람이 옮겨 적으면, 앞을
              다시 계산했을 때 뒤만 옛 값으로 남습니다.
            </p>
            <ul>{vocabulary.values.map(entry)}</ul>
          </>
        )}
      </div>
    </aside>
  )
}

/**
 * 입력 칸 하나. **서버의 `ParamSpec` 이 모양을 정한다.**
 *
 * 참조(`@…`)를 값과 같은 칸에서 다루는 이유: 사람은 "게이지 길이" 하나를 정할
 * 뿐이고, 그것이 시편에서 오는지 손으로 넣는지가 다른 개념일 이유가 없다.
 */
/**
 * 오가는 것의 갈래별 모양. **셋을 한 색으로 칠하지 않는다.**
 *
 * **갈래는 영어, 변수는 한글이다.** 「열」 은 이 저장소에서 thermal 로 읽힐
 * 자리가 있고(열전도·비열이 함께 산다), 「값」 은 무엇이든 값이라 갈래 이름으로
 * 아무것도 안 가른다. 반대로 변수 이름은 한글이어야 한다 — `strain_engineering`
 * 이 무엇인지는 코드를 읽어야 알고, 그러면 아무도 안 읽는다.
 */
const CARRY_STYLE: Record<CarryKind, { label: string; className: string }> = {
  channel: { label: 'channel', className: 'border-sky-300 text-sky-700 dark:text-sky-300' },
  scalar: { label: 'scalar', className: 'border-violet-300 text-violet-700 dark:text-violet-300' },
  specimen: {
    label: 'specimen',
    className: 'border-amber-300 text-amber-700 dark:text-amber-300',
  },
}

/**
 * 이 단계가 **받는 것과 내는 것.**
 *
 * 갈래를 색으로 가른다 — 곡선의 **열**과 스칼라 **값**과 시편에서 오는 것은
 * 서로 다른 데서 오고, 없을 때 할 일도 다르다. 열이 없으면 앞 단계를 켜야
 * 하고, 시편 값이 없으면 시편 기록을 고쳐야 한다.
 *
 * **없는 것은 지우지 않고 흐리게 둔다.** 안 보이면 「이 단계는 그걸 안 쓰는구나」
 * 로 읽힌다 — 못 받고 있다는 사실이 사라진다.
 */
function StepCarry({ io }: { io: StepIO }) {
  if (io.takes.length === 0 && io.makes.length === 0) return null
  const row = (title: string, items: Carried[]) =>
    items.length === 0 ? null : (
      <div className="flex flex-wrap items-baseline gap-1">
        <span className="text-muted-foreground w-12 shrink-0 text-xs">{title}</span>
        {items.map((one) => {
          const style = CARRY_STYLE[one.kind] ?? CARRY_STYLE.channel
          return (
            <Badge
              key={`${one.kind}:${one.key}`}
              variant="outline"
              className={`h-5 gap-1 text-[10px] ${style.className} ${
                one.present ? '' : 'opacity-40 line-through'
              }`}
              /* **계산이 쓰는 이름을 여기 남긴다.** 레시피와 덱은 그 이름으로
                 적히므로, 한글만 보이면 둘을 이어 붙일 수 없다. */
              title={
                one.present
                  ? `${style.label} · ${one.key}`
                  : `${style.label} · ${one.key} — 이 자리에 아직 없습니다`
              }
            >
              <span className="font-mono opacity-60">{style.label}</span>
              {one.label}
            </Badge>
          )
        })}
      </div>
    )

  return (
    <div className="bg-muted/30 space-y-1 rounded-md border p-2">
      {row('받는 것', io.takes)}
      {row('내는 것', io.makes)}
    </div>
  )
}

/** 숫자 칸에 이을 수 있는 값 하나 — 시편이 주는 것이거나 앞 단계가 내는 것. */
interface LinkCandidate {
  key: string
  label: string
  si_unit: string
  dimension?: string | null
  /** 지금 값. 앞 단계가 내는 것은 돌려 보기 전에는 모른다. */
  value: number | null
  source?: string | null
  /** 앞 단계가 내는 값이면 그 단계 이름. */
  madeBy?: string
}

function ParamField({
  param,
  value,
  columns,
  columnInfo,
  inputs,
  made = [],
  catalog,
  options,
  disabled = false,
  onChange,
}: {
  param: StepParam
  value: unknown
  /** 이 단계의 옵션 전체. `unit_from` 이 가리키는 칸의 값을 여기서 읽는다. */
  options: Record<string, unknown>
  columns: string[]
  /** 등록된 단계들. **가리키는 값의 이름이 여기 있다**(`makes_values`). */
  catalog: Map<string, ProcessingStep>
  /** 열 이름 → 그 이름의 뜻. 고르는 자리에서 바로 읽게 한다. */
  columnInfo: Map<string, { label: string; si_unit: string; help?: string | null }>
  /**
   * 바깥에서 들어오는 값 — 시편 치수와 단면적.
   *
   * **이름과 값을 둘 다 갖고 있어야 한다.** 이름만 알면 이어 붙일 수는 있어도
   * 그것이 몇인지 못 보여 주고, 몇인지 모르면 고칠지 말지를 못 정한다.
   */
  inputs: Map<string, ProcessingScalar>
  /** 이 단계 앞의 단계들이 내는 값 — 단위가 맞으면 「자동 연결」 후보에 든다. */
  made?: LinkCandidate[]
  disabled?: boolean
  onChange: (value: unknown) => void
}) {
  const referenced = isReference(value)

  /**
   * **저장은 SI, 화면은 실무 단위.** CAE 는 길이를 mm 로 쓴다 — `0.05` 를 치라고
   * 하면 사람이 `50` 을 치고, 그러면 1000배 틀린 곡선이 조용히 나온다. 재료
   * 화면의 시편 폼은 이미 mm 로 받고 있어서 앱 안에서 단위가 갈려 있기도 했다.
   *
   * 환산표는 `modules/tests/units` 하나뿐이다 — 곡선 축도 같은 것을 쓴다.
   */
  const shown = display(param.unit, param.dimension)
  /**
   * 칸에 단위가 없고 **열이 정하는 칸**(`unit_from` — 구간 자르기 · 재샘플의 시작 · 끝)이면 그 열.
   *
   * **배지와 환산이 같은 단위를 읽는다.** 전에는 배지만 열의 표시 단위(°C · mm · MPa)를 적고
   * 환산은 칸의 단위(없음)로 해서, 25 °C 라고 친 값이 25 K 로, 10 mm 가 10 m 로 나갔다
   * (2026-10-04). 열 선언에는 차원이 없어 단위만으로 읽는다 — 배지도 그렇게 읽는다.
   */
  const byColumn =
    !param.unit && param.unit_from
      ? columnInfo.get(String(options[param.unit_from] ?? ''))
      : undefined
  const siUnit = byColumn ? byColumn.si_unit : param.unit
  const siDimension = byColumn ? null : param.dimension
  const numeric = param.type === 'float' || param.type === 'int'
  /**
   * 칸 이름 옆에 붙일 **단위 또는 물리량 이름.**
   *
   * 「시작 / 끝」 두 칸만 놓고는 무엇을 넣는 칸인지 알 수 없다(실사용
   * 2026-09-01). 수를 받는 칸에 단위가 없는 것은 빈 칸보다 나쁘다 — 사람이
   * 짐작해서 채우고, 짐작이 틀려도 계산은 그냥 돈다.
   *
   * 세 갈래로 푼다.
   *
   *   1. 단위가 있으면 그것       `(mm)` · `(Pa)`
   *   2. 열이 정하는 칸이면 그 열  `curve.crop` 의 시작·끝 — 기준 열이 변형률이면
   *                              무차원이고 온도면 K 다(`unit_from`)
   *   3. 무차원이지만 차원이 있으면 이름   `(변형률)` — 단위가 `1` 이라 1번이
   *                              아무것도 못 내는 자리다
   *
   * **화면이 이름을 짓지 않는다.** 셋 다 서버 선언(`ParamSpec`)과 표
   * (`shared/units`)에서 온다.
   */
  const badge = (() => {
    if (shown.unit) return shown.unit
    if (param.unit_from) {
      if (byColumn) {
        // 환산(`toSi` · `fromSi`)과 같은 단위다.
        const columnUnit = display(siUnit, siDimension)
        if (columnUnit.unit) return columnUnit.unit
        // 열도 무차원이면 열 이름을 적는다 — 「시작 (공칭 변형률)」.
        return byColumn.label
      }
      return undefined
    }
    // 무차원이라 단위가 빈 자리. 차원 이름이 그 뜻을 말한다.
    return param.dimension ? (DIMENSION_LABELS[param.dimension] ?? param.dimension) : undefined
  })()
  /** 잠금은 **세 갈래 모두**에 붙는다. 숫자 칸에만 붙이면, 조건이 걸린 칸이
   *  나중에 choice 로 바뀌었을 때 조용히 안 잠긴다. */
  const rowClass = `grid grid-cols-[9rem_1fr] gap-2 ${
    disabled ? 'pointer-events-none opacity-40' : ''
  }`
  // **나누기만 하면 안 된다.** 섭씨는 원점이 달라서 25 °C 를 25 K 로 보내면
  // -248 °C 가 된다. 환산은 `units` 의 짝 함수를 쓴다.
  const toSi = (value: number) => fromDisplay(value, siUnit, siDimension)
  const fromSi = (value: number) => toDisplay(value, siUnit, siDimension)

  /** 타이핑 중인 글자. 확정된 값과 나눠 두지 않으면 소수점이 지워진다. */
  const [draft, setDraft] = useState<string | null>(null)
  const text =
    draft ??
    (value === null || value === undefined
      ? ''
      : numeric
        ? String(Number((fromSi(Number(value))).toPrecision(12)))
        : String(value))

  if (param.type === 'choice') {
    return (
      <div className={`${rowClass} items-center`} aria-disabled={disabled || undefined}>
        <Label className="text-xs">{param.label}</Label>
        <Select value={String(value ?? '')} onValueChange={onChange} disabled={disabled}>
          <SelectTrigger className="h-8" aria-label={param.label}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {param.choices.map((choice) => (
              <SelectItem key={choice} value={choice}>
                {/* **값은 안 바꾼다.** `linear_regression` 은 레시피 JSON 과
                    결과 스냅샷에 저장되는 계약이라, 한국어로 바꾸면 저장된
                    레시피가 전부 깨진다. 보여 줄 이름만 서버가 따로 준다. */}
                {param.choice_labels?.[choice] ?? choice}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
    )
  }

  // 열 이름을 받는 칸은 자유 입력보다 목록이 낫다 — 오타 하나가 '열이 없습니다'
  // 로 끝나고, 어떤 이름이 있는지는 화면만 안다.
  //
  // **어느 칸이 열을 받는지는 서버가 말한다**(`ParamSpec.role`). 전에는 여기에
  // `['x','column','strain','stress',...]` 를 적어 뒀는데, 열을 받는 칸을 가진
  // 계산을 새로 만들면 이 목록에도 이름을 더해야 했다 — 안 더하면 자유 입력이
  // 되고, `ParamSpec` 이 곧 화면의 칸이라는 D7 의 약속이 거기서 깨졌다.
  if (param.role === 'column' && columns.length) {
    return (
      <div className={`${rowClass} items-center`} aria-disabled={disabled || undefined}>
        <Label className="text-xs">{param.label}</Label>
        <Select value={String(value ?? '')} onValueChange={onChange} disabled={disabled}>
          <SelectTrigger className="h-8" aria-label={param.label}>
            <SelectValue placeholder="열을 고르세요" />
          </SelectTrigger>
          <SelectContent>
            {/* **이름과 뜻을 같이 낸다.** `strain_true_plastic` 만 있으면 그게
                무엇인지 코드를 읽어야 알고, 뜻이 필요한 순간은 목록을 여는 때가
                아니라 **고르는 이 순간**이다. */}
            {columns.map((column) => {
              const info = columnInfo.get(column)
              return (
                <SelectItem key={column} value={column}>
                  <span className="flex flex-col items-start">
                    <span className="font-mono text-xs">{column}</span>
                    {info && (
                      <span className="text-muted-foreground text-xs">
                        {info.label}
                        {display(info.si_unit).unit && ` (${display(info.si_unit).unit})`}
                      </span>
                    )}
                  </span>
                </SelectItem>
              )
            })}
          </SelectContent>
        </Select>
      </div>
    )
  }

  /**
   * 이 칸에 이어 붙일 수 있는 값들. **이름이 맞는 것이 맨 앞이다.**
   *
   * 하나뿐이면 단추 하나, 여럿이면 목록을 낸다 — 고를 것이 없는데 목록을 내면
   * 누르는 수만 는다.
   */
  const best = referenceFor(param, inputs)
  const fromInputs: LinkCandidate[] = referencesFor(param, inputs)
  /**
   * 앞 단계가 내는 값은 **단위가 맞을 때만** 후보다. 단위가 칸에 적혀 있지 않으면(구간 자르기의
   * 시작 · 끝) 그 칸이 따르는 열의 단위로 견준다 — 변형률 열이면 무차원 값만 든다.
   */
  const unitHere = param.unit
    ? param.unit
    : param.unit_from
      ? columnInfo.get(String(options[param.unit_from] ?? ''))?.si_unit
      : undefined
  const fromSteps =
    unitHere === undefined
      ? []
      : made.filter(
          (one) => one.si_unit === unitHere && !fromInputs.some((item) => item.key === one.key)
        )
  const candidates: LinkCandidate[] = [...fromInputs, ...fromSteps]

  /** 이어 붙인 값이 지금 얼마인가. **몇인지 모르면 고칠지 말지를 못 정한다.** */
  const linkedName = referenced ? referenceKey(String(value)) : ''
  const linked: LinkCandidate | null = referenced
    ? (inputs.get(linkedName) ?? made.find((one) => one.key === linkedName) ?? null)
    : null
  const linkedShown =
    linked && linked.value !== null
    ? `${Number(toDisplay(linked.value, linked.si_unit, linked.dimension).toPrecision(6))}${
        display(linked.si_unit, linked.dimension).unit
          ? ` ${display(linked.si_unit, linked.dimension).unit}`
          : ''
      }`
    : null

  return (
    <div className={`${rowClass} items-start`} aria-disabled={disabled || undefined}>
      <Label className="pt-1.5 text-xs">
        {param.label}
        {badge && <span className="text-muted-foreground ml-1">({badge})</span>}
      </Label>
      <div className="space-y-1">
        {referenced ? (
          /* **상태와 동작이 비슷하게 생기면 안 된다.** 뱃지와 버튼을 나란히
             두었더니 "어느 걸 눌러야 하나" 가 됐다. 지금 무엇을 쓰는지는
             문장으로 말하고, 누를 것은 버튼 하나만 남긴다.
             원문(`@specimen_gauge_length`)을 그대로 보이면 이게 무엇인지
             코드를 읽어야 안다. */
          <div className="flex items-center gap-2">
            <span className="text-muted-foreground flex items-center gap-1 text-xs">
              <Link2 className="size-3" />
              {/* **자동이라는 것을 말한다.** 「쓴다」만으로는 지금 숫자를 한 번
                  베낀 것인지, 돌릴 때마다 다시 가져오는 것인지 알 수 없다 —
                  그 둘은 곡선을 다시 처리했을 때 갈린다. */}
              {isOptionalReference(value) ? '있으면 ' : '앞 단계의 '}
              <b className="text-foreground">
                {referenceLabel(String(value), inputs, catalog)}
              </b>
              를 자동으로 가져옵니다
              {/* **있으면 쓰는 참조가 지금 없으면 그렇다고 말한다** — 굽힘의 하중 스팬이면
                  그것이 곧 「3점」 이다. 말하지 않으면 4점 시편에서 값을 빠뜨린 것을 모른다. */}
              {isOptionalReference(value) && !linked && (
                <b className="text-foreground"> · 지금 없음(비움)</b>
              )}
              {/* **규격의 공칭과 그 시편의 실측은 뜻이 조금 다르다.** 얼마인지
                  보여 주지 않으면 고칠지 말지를 판단할 수 없다. */}
              {linkedShown && <b className="text-foreground"> · 지금 {linkedShown}</b>}
              {/* **어디서 온 값인가.** 치수가 세 곳에 살 수 있게 되면서(v1.118.0)
                  "어느 게 맞느냐" 를 묻게 됐다. 답이 안 보이면 그 자리가 조용히
                  틀리는 자리가 된다. */}
              {linked?.source && SOURCE_LABEL[linked.source] && (
                <span className="text-muted-foreground" title={SOURCE_HELP[linked.source]}>
                  {' '}
                  ({SOURCE_LABEL[linked.source]})
                </span>
              )}
            </span>
            <Button
              size="sm"
              variant="outline"
              className="ml-auto h-7 shrink-0 text-xs"
              title="지금 값을 그대로 옮겨 담고 자동 연결을 끊습니다. 그 뒤로는 곡선을 다시 처리해도 이 숫자가 그대로 남습니다."
              onClick={() =>
                onChange(
                  linked && linked.value !== null
                    ? linked.value
                    : isOptionalReference(value)
                      ? null
                      : (param.default ?? null)
                )
              }
            >
              숫자로 고정
            </Button>
          </div>
        ) : (
          <div className="flex items-center gap-2">
            {/* **`type="number"` 를 쓰지 않는다.** 값이 상태에 매여 있는데
                `Number("0.")` 이 `0` 이라, 소수점을 찍는 순간 되돌아가 지워졌다 —
                12.12 를 칠 수가 없었다. 글자는 그대로 두고 숫자로 읽히는
                동안에만 위로 올린다. */}
            <Input
              className="h-8"
              inputMode={numeric ? 'decimal' : 'text'}
              value={text}
              onChange={(event) => {
                const raw = event.target.value
                setDraft(raw)
                if (raw === '' || raw === '-') return onChange(null)
                if (!numeric) return onChange(raw)
                const parsed = Number(raw)
                // '0.' · '1e' 처럼 아직 숫자가 아닌 중간 상태는 올리지 않는다.
                if (Number.isFinite(parsed)) onChange(toSi(parsed))
              }}
              onBlur={() => setDraft(null)}
              aria-label={param.label}
            />
            {candidates.length === 1 && (
              <Button
                size="sm"
                variant="ghost"
                className="h-7 shrink-0 text-xs"
                title={
                  candidates[0].madeBy
                    ? `앞 단계 「${candidates[0].madeBy}」 가 내는 ${candidates[0].label} 을 돌릴 때마다 가져옵니다.`
                    : `${candidates[0].label} 을 돌릴 때마다 다시 가져옵니다. 손으로 옮겨 적으면 원본이 바뀌었을 때 어긋납니다.`
                }
                onClick={() => onChange(`@${candidates[0].key}`)}
              >
                {/* **자동이라는 것이 이름에 있어야 한다.** 「쓰기」만으로는
                    지금 숫자를 베끼는 것인지 이어 두는 것인지 알 수 없다. */}
                <Link2 className="size-3" />
                자동 연결 · {candidates[0].label}
              </Button>
            )}
            {candidates.length > 1 && (
              /* **여럿일 때만 목록이다.** 줄마다 이름과 지금 값을 적는다 —
                 전에는 버튼 이름이 전부 '참조' 라, 잘못 누르면 게이지 길이
                 자리에 두께가 들어가고 변형률이 조용히 50배 틀렸다. */
              <Select value="" onValueChange={(key) => onChange(`@${key}`)}>
                <SelectTrigger size="sm" className="h-7 w-44 shrink-0 text-xs">
                  <Link2 className="size-3" />
                  <SelectValue placeholder="자동 연결" />
                </SelectTrigger>
                <SelectContent>
                  {candidates.map((one) => (
                    <SelectItem key={one.key} value={one.key}>
                      <span className="flex items-center gap-2">
                        {one.label}
                        <span className="text-muted-foreground text-xs">
                          {one.value === null
                            ? '돌려 보면 정해짐'
                            : `${Number(
                                toDisplay(one.value, one.si_unit, one.dimension).toPrecision(6)
                              )}${
                                display(one.si_unit, one.dimension).unit
                                  ? ` ${display(one.si_unit, one.dimension).unit}`
                                  : ''
                              }`}
                        </span>
                        {/* **무엇이 권장인지 순서만으로는 안 보인다.** */}
                        {one.key === best?.key && (
                          <span className="text-muted-foreground text-xs">· 이름이 맞음</span>
                        )}
                        {one.madeBy && (
                          <span className="text-muted-foreground text-xs">
                            · 「{one.madeBy}」 이 냄
                          </span>
                        )}
                      </span>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </div>
        )}
        {param.help && <p className="text-muted-foreground text-xs">{param.help}</p>}
      </div>
    </div>
  )
}

/**
 * 지금 단계를 레시피로 저장한다.
 *
 * **레시피 없이는 배치를 걸 수 없다.** 한 건으로 단계를 맞춘 뒤 나머지 20건에
 * 같은 것을 거는 것이 실제 작업 흐름인데, 그 '같은 것' 에 이름을 붙이는 자리가
 * 여기 말고 없었다 — 레시피 테이블은 진작 있었는데 화면에서 만들 길이 없었다.
 */
function SaveRecipeDialog({
  steps,
  testTypeKey,
  workspaces,
  onClose,
  onSaved,
}: {
  steps: RecipeStep[]
  testTypeKey: string
  workspaces: { slug: string; name: string }[]
  onClose: () => void
  onSaved: (label: string) => void
}) {
  const [label, setLabel] = useState('')
  const [owner, setOwner] = useState(workspaces[0]?.slug ?? '')
  const [error, setError] = useState<Error | null>(null)
  const [busy, setBusy] = useState(false)

  async function save() {
    setBusy(true)
    setError(null)
    try {
      // **key 는 안 보낸다 — 서버가 짓는다.** key 는 전사에서 하나라(ADR 0035) 사람이
      // 적게 하면 옆 부서가 먼저 쓴 이름 때문에 막힌다. 사람이 읽는 것은 이름이다.
      await processingApi.createRecipe({
        label,
        description: null,
        test_type_key: testTypeKey,
        steps: steps as unknown as Record<string, never>[],
        is_active: true,
        owner_workspace_slug: owner || null,
      })
      onSaved(label)
    } catch (caught) {
      setError(caught instanceof Error ? caught : new Error('저장하지 못했습니다.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onOpenChange={(next) => !next && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>레시피로 저장</DialogTitle>
          <DialogDescription>
            지금 {steps.length}단계를 이름 붙여 저장합니다. 저장하면 시험 목록에서 여러
            건을 골라 한 번에 걸 수 있습니다.
          </DialogDescription>
        </DialogHeader>

        <ErrorNotice error={error} />

        <div className="space-y-3">
          <div className="space-y-1.5">
            <Label htmlFor="recipe-label">이름</Label>
            <Input
              id="recipe-label"
              value={label}
              placeholder="인장 표준 (사내규격)"
              onChange={(event) => setLabel(event.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            {/* **등록 부서** — 권한이 아니다. 고치는 사람은 나(등록자)와, 내가 「권한」 에서
                편집을 준 부서, 자료 관리자다(ADR 0035). */}
            <Label htmlFor="recipe-owner">등록 부서</Label>
            <Select value={owner} onValueChange={setOwner}>
              <SelectTrigger id="recipe-owner">
                <SelectValue placeholder="부서를 고르세요" />
              </SelectTrigger>
              <SelectContent>
                {workspaces.map((workspace) => (
                  <SelectItem key={workspace.slug} value={workspace.slug}>
                    {workspace.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            취소
          </Button>
          <Button onClick={save} disabled={busy || !label || !owner}>
            저장
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
