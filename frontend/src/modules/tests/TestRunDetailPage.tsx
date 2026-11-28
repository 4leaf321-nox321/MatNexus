/**
 * 시험 상세 — 곡선, 장비 요약값, 원본.
 *
 * **장비가 계산한 값과 우리가 계산한 값을 나란히 둔다**(`source`). 지금은 장비
 * 값만 있지만, Phase 3 에서 우리 계산이 붙으면 같은 표에서 대조된다. 둘이 크게
 * 다르면 뭔가 잘못된 것이고, 섞어 두었다면 그 사실을 영영 모른다.
 *
 * 원본 내려받기와 다시 읽기를 여기 두는 이유: 파서가 못 읽었을 때 사람이 파일을
 * 열어 보고, 파서를 고친 뒤 다시 돌릴 수 있어야 한다. 그 경로가 없으면 실패한
 * 업로드는 서버 파일시스템을 직접 뒤지는 수밖에 없다.
 */

import { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  Check,
  ChevronDown,
  Circle,
  Download,
  Maximize2,
  Minimize2,
  Pencil,
  RefreshCw,
  Trash2,
} from 'lucide-react'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'

import { backTarget, materialTarget } from '@/modules/tests/backTarget'
import type { BackTarget } from '@/modules/tests/backTarget'

import { ProcessingPanel } from '@/modules/processing/ProcessingPanel'
import { ResultsPanel } from '@/modules/processing/ResultsPanel'
import { CurveChart } from '@/modules/tests/CurveChart'
import { EditRunDialog } from '@/modules/tests/EditRunDialog'
import { RUN_STATUS_LABEL, isPending, testsApi } from '@/modules/tests/api'
import type { TestConditionField, TestRunDetail } from '@/modules/tests/api'
import {
  axisOptionsFor,
  groupCurveFamilies,
  memberLabel,
  resolveAxes,
} from '@/modules/tests/curves'
import { NOTABLE_DIFFERENCE, pairSummaries } from '@/modules/tests/summaries'
import { axisLabel, formatValue, toDisplay } from '@/shared/units'
import { HoldPanel } from '@/modules/tests/HoldPanel'
import { useAuth } from '@/shared/auth/AuthContext'
import { ErrorNotice } from '@/shared/components/ErrorNotice'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/shared/components/ui/dropdown-menu'
import { ConfirmDialog } from '@/shared/components/ConfirmDialog'
import { canEdit, lockedTitle } from '@/modules/ownership/access'
import { AccessLine } from '@/modules/ownership/AccessLine'
import { CodeChip } from '@/shared/components/CodeChip'
import { PageHeader } from '@/shared/components/PageHeader'
import { Badge } from '@/shared/components/ui/badge'
import { Button } from '@/shared/components/ui/button'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/shared/components/ui/table'
import { hasViscoelasticTab } from '@/modules/tests/capabilities'
import { runProgress } from '@/modules/tests/progress'
import { ViscoelasticPanel } from '@/modules/viscoelastic/ViscoelasticPanel'
import { ViscoelasticSummary } from '@/modules/viscoelastic/ViscoelasticSummary'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/shared/components/ui/tabs'
import { useResource } from '@/shared/hooks/useResource'
import { RecordName } from '@/shared/components/RecordName'

/** 주소로 열 수 있는 탭(`?tab=`). 모르는 값이면 원본 탭이다. */
const DETAIL_TABS = ['source', 'process', 'viscoelastic', 'results']

export default function TestRunDetailPage() {
  const { id = '' } = useParams<{ id: string }>()
  const navigate = useNavigate()
  // **목록이 넘겨 준 「왔던 자리」.** 없으면(주소를 직접 쳤거나 재료에서 왔다)
  // 아래에서 재료로 돌린다. 화면이 스스로 추측하지 않는다 — 시험 목록의 주소는
  // 부서 슬러그를 알아야 만들 수 있는데, 여기는 그것을 모른다.
  const location = useLocation()
  const from = (location.state as { from?: BackTarget } | null)?.from
  const run = useResource(() => testsApi.run(id), [id])
  const types = useResource(() => testsApi.types(), [])
  const [axes, setAxes] = useState<{ x: string; y: string } | null>(null)
  const [action, setAction] = useState<Error | null>(null)
  const [removing, setRemoving] = useState(false)
  const [editing, setEditing] = useState(false)
  /** 이 시험 종류로 쓸 수 있는 형식들. **키를 외워서 치게 할 수는 없다.** */
  /**
   * 종류를 바꿀 수 있나. **아직 아무것도 안 나온 시험만** — 곡선이나 처리
   * 결과가 있으면 그것들이 무엇의 결과인지 알 수 없게 된다.
   *
   * 서버가 최종 판정을 한다(409). 여기서 감추는 것은 **눌러도 막히는 것을
   * 보여 주지 않으려는 것**뿐이다.
   */
  const retypable = (run.data?.curves?.length ?? 0) === 0 && !run.data?.adopted_result_id

  const formats = useResource(
    () => testsApi.formats(run.data?.test_type_key ?? undefined),
    [run.data?.test_type_key]
  )
  /** 다시 읽기가 무엇으로 걸렸는지. **말 안 하면 눌렸는지도 모른다.** */
  const [notice, setNotice] = useState<string | null>(null)

  const { user } = useAuth()
  /**
   * 레시피를 올릴 부서 — **내가 속한 부서 전부**, 소속이 맨 앞(ADR 0035 3단계 — 전에는
   * 관리자인 부서만이라 평범한 멤버에게 「레시피로 저장」 이 안 보였다).
   */
  const managed = [...(user?.memberships ?? [])]
    .sort(
      (a, b) =>
        Number(b.slug === user?.home_workspace_slug) - Number(a.slug === user?.home_workspace_slug)
    )
    .map((membership) => ({ slug: membership.slug, name: membership.name }))

  const item = run.data
  /** 장비 값과 우리 값을 같은 줄에. 짝이 있는 것이 위로 온다. */
  const pairs = useMemo(() => pairSummaries(item?.summary ?? []), [item?.summary])
  /** 원본 탭 왼쪽 열(요약값 · 장비 시편 정보)에 그릴 것이 있나 — 없으면 곡선이 한 열을 다 쓴다. */
  const hasSide =
    !!item && (item.summary.length > 0 || Object.keys(item.source_metadata).length > 0)
  const pending = item ? isPending(item.status) : false

  // 읽는 중이면 스스로 따라간다 — 올린 직후 이 화면으로 오는 경우가 흔하다.
  useEffect(() => {
    if (!pending) return
    const timer = setInterval(() => run.reload(), 3000)
    return () => clearInterval(timer)
  }, [pending, run])

  /** 지금 켠 탭. **진행 띠가 눌러서 데려간다** — 「채택하러 가기」 가 말만 하고
   *  사람이 탭을 다시 찾아야 하면 그 안내는 절반만 한 것이다.
   *
   *  **주소로도 연다**(`?tab=results`, 2026-10-04). 채택 검토대의 「이 시험 열기」 가 결과
   *  탭으로 데려가야 하는데, 주소에 탭이 없으면 늘 원본 탭에 떨어져 사람이 다시 찾았다. */
  const [tab, setTab] = useState(() => {
    const asked = new URLSearchParams(location.search).get('tab')
    return asked && DETAIL_TABS.includes(asked) ? asked : 'source'
  })
  // **전체 화면.** 곡선과 표를 나란히 보는 화면이라 폭이 곧 읽히는 양이다 —
  // 사이드바·머리말이 덮는 자리를 잠시 걷는다. 탭은 그대로 두고 자리만 넓히므로
  // 들어가고 나올 때 보던 것을 잃지 않는다.
  const [full, setFull] = useState(false)

  useEffect(() => {
    if (!full) return
    // Esc 로 나온다 — 화면을 덮는 것에는 늘 손쉬운 출구가 있어야 한다.
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setFull(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [full])

  const definition = useMemo(
    () => (types.data ?? []).find((t) => t.key === item?.test_type_key),
    [types.data, item?.test_type_key],
  )
  // `?? []` 를 그대로 두면 매 렌더마다 새 배열이라 아래 useEffect 가 계속 돈다.
  const channels = useMemo(() => definition?.channels ?? [], [definition])

  /**
   * 점탄성 탭을 보여 줄지. **시험 종류 키를 박지 않는다.**
   *
   * `test_type_key === 'dma_sweep'` 으로 두면 부서가 자기 DMA 종류를 만드는
   * 순간(D7 — 정의는 데이터다) 그 시험에는 탭이 안 뜬다. 대신 **저장·손실
   * 탄성률 채널이 있는가**를 본다 — 그 둘이 있으면 겹치고 맞출 수 있다.
   */
  const isViscoelastic = useMemo(
    // **요건은 `capabilities` 에 있다.** 장비 파일 정의 화면이 「이 매핑이면 점탄성
    // 탭이 열립니다」 를 미리 보여 주는데, 두 곳이 각자 적으면 한쪽만 고쳐진 채
    // 「열린다더니 안 뜬다」 가 된다.
    () => hasViscoelasticTab(channels.map((channel) => channel.key)),
    [channels]
  )

  /**
   * 어느 곡선을 볼 것인가. **한 시험이 곡선을 여럿 가진다.**
   *
   * TA DMA850 주파수-온도 스윕은 `[step]` 마다 별개 측정이라 곡선이 6벌 나온다.
   * 고를 수 없던 때는 저장은 다 돼 있는데 **화면에서 하나도 안 보였다** — 목록·
   * 상세·차트가 전부 `raw` 키만 찾았고, 표가 여럿인 파일에는 그 키가 없다.
   */
  const curves = useMemo(() => item?.curves ?? [], [item])

  // 묶고 고르는 규칙은 `curves.ts` 에 있다 — 화면 안에 있으면 시험할 수 없고,
  // 시험할 수 없으면 같은 결함이 반복된다(실제로 두 번 났다).
  const families = useMemo(() => groupCurveFamilies(curves), [curves])

  const [familyName, setFamilyName] = useState<string | null>(null)
  const activeFamily = families.find((f) => f.name === familyName) ?? families[0] ?? null

  const [curveKey, setCurveKey] = useState<string | null>(null)
  const activeCurve =
    activeFamily?.items.find((c) => c.key === curveKey) ?? activeFamily?.items[0] ?? null

  const axisOptions = useMemo(
    () => axisOptionsFor(activeCurve, channels),
    [activeCurve, channels],
  )

  // 곡선을 바꾸면 축이 그 곡선에 없을 수 있다. **바꿀 때마다 확인한다** —
  // 안 하면 "이 시험에 없는 채널입니다: step_time" 이 뜬다(실제로 떴다).
  useEffect(() => {
    const next = resolveAxes(axes, axisOptions)
    if (next !== axes) setAxes(next)
  }, [axes, axisOptions])

  const curve = useResource(
    () =>
      item?.status === 'parsed' && axes
        ? testsApi.curve(id, {
            x: axes.x,
            y: axes.y,
            curve: activeCurve?.key,
            maxPoints: 1200,
          })
        : Promise.resolve(null),
    [id, item?.status, axes?.x, axes?.y, activeCurve?.key],
  )

  const xChannel = axisOptions.find((c) => c.key === axes?.x)
  const yChannel = axisOptions.find((c) => c.key === axes?.y)
  const points = useMemo<[number, number][]>(
    () =>
      (curve.data?.points ?? []).map(([x, y]) => [
        // 차원까지 넘긴다. 변형률과 tan δ 는 저장 단위가 둘 다 `1` 이라
        // 단위만으로는 못 가른다 — 변형률만 %로 보여야 한다.
        toDisplay(x, xChannel?.si_unit, xChannel?.dimension),
        toDisplay(y, yChannel?.si_unit, yChannel?.dimension),
      ]),
    [
      curve.data,
      xChannel?.si_unit,
      xChannel?.dimension,
      yChannel?.si_unit,
      yChannel?.dimension,
    ],
  )

  async function download() {
    setAction(null)
    try {
      await testsApi.downloadSource(id, item?.source_filename ?? 'source.dat')
    } catch (caught) {
      // 링크였을 때는 이 오류가 새 탭에서 나 화면에 안 보였다.
      setAction(caught instanceof Error ? caught : new Error('원본을 받지 못했습니다.'))
    }
  }

  /**
   * 다시 읽는다.
   *
   * `profileKey` 를 안 주면 **지금 정해진 대로** 읽는다 — 고정을 골라 뒀으면
   * 그것이 이어진다. `null` 이면 고정을 풀고 자동으로 되돌린다.
   */
  /**
   * 종류를 바로잡는다. **아직 아무것도 안 나온 시험만** — 서버가 막는다.
   *
   * 이름이 바뀌므로 목록을 다시 읽는다. 바뀐 이름을 말해 주지 않으면, 사람은
   * 자기가 보던 시험을 목록에서 못 찾는다.
   */
  async function retype(testTypeKey: string) {
    setAction(null)
    try {
      const done = await testsApi.retype(id, testTypeKey)
      setNotice(done.message)
      run.reload()
    } catch (caught) {
      setAction(caught instanceof Error ? caught : new Error('종류를 바꾸지 못했습니다.'))
    }
  }

  async function reparse(profileKey?: string | null) {
    setAction(null)
    try {
      const done = await testsApi.reparse(id, profileKey)
      setNotice(done.message)
      run.reload()
    } catch (caught) {
      setAction(caught instanceof Error ? caught : new Error('다시 읽기에 실패했습니다.'))
    }
  }

  async function remove() {
    setAction(null)
    setRemoving(false)
    try {
      await testsApi.remove(id)
      navigate('/materials')
    } catch (caught) {
      setAction(caught instanceof Error ? caught : new Error('삭제에 실패했습니다.'))
    }
  }

  /** 이 시험의 재료. 「뒤로」 와 별개다 — 그쪽은 왔던 자리로 간다. */
  const material = materialTarget(item ?? null)

  return (
    /* **이 화면만 넓다.** 처리 탭이 순서도·단계·곡선 셋을 나란히 놓는 작업
       화면이라 4xl(896px)에서는 곡선이 손바닥만 해진다. 다른 화면은 읽는
       화면이라 좁은 것이 맞다 — 여기만 넓힌다. */
    <div>
      {editing && item && (
        <EditRunDialog
          run={item}
          testType={definition ?? null}
          onClose={() => setEditing(false)}
          onDone={(message) => {
            setEditing(false)
            setNotice(message)
            run.reload()
          }}
        />
      )}
      <ConfirmDialog
        open={removing}
        title="이 시험을 지웁니다"
        body={
          <>
            <b className="font-mono">{item?.record_name}</b> 이 목록에서 사라집니다.
            원본 파일과 처리 결과도 함께 가려집니다.
          </>
        }
        onConfirm={remove}
        onClose={() => setRemoving(false)}
      />

      <PageHeader
        // **이 화면은 길다.** 곡선·요약값·처리 단계·결과가 탭마다 쌓여, 아래로
        // 내려가면 어느 시험을 보고 있었는지가 화면에서 사라진다.
        sticky
        title={
          item ? (
            // **번호가 이름 곁에 선다**(ADR 0043) — 이름은 옮기면 바뀌고 길어서 말로 못 전한다.
            <span className="inline-flex flex-wrap items-baseline gap-2">
              <RecordName name={item.record_name} />
              <CodeChip code={item.code} />
            </span>
          ) : (
            '시험'
          )
        }
        description={
          item ? (
            <>
              {item.test_type_label}
              {/* **재료로 가는 길이 여기다.** 목록에서 들어오면 「뒤로」 는 목록으로
                  가므로(`backTarget`), 이 이름이 링크가 아니면 이 시험이 어느 재료
                  것인지 보이기만 하고 갈 수는 없다. */}
              {material ? (
                <>
                  {' · '}
                  <Link
                    to={material.to}
                    className="hover:text-foreground underline underline-offset-2"
                  >
                    <RecordName name={material.label} />
                  </Link>
                </>
              ) : (
                item.material_name && ` · ${item.material_name}`
              )}
            </>
          ) : undefined
        }
        created={item?.created_at}
        // **왔던 자리로 돌려보낸다.** 규칙은 `backTarget` 이 갖는다 — 화면에
        // 박아 두면 시험할 데가 없다.
        back={backTarget(from, item ?? null)}
        actions={
          <>
            <Button variant="outline" size="sm" onClick={download} disabled={!item}>
              <Download className="size-4" />
              원본
            </Button>
            {/* **등록한 뒤에 적을 자리.** 지그·시험자·조건과 원본 교체 — 일괄
                수정은 한 칸씩이고 단위 딸린 조건은 못 받는다(VOC 2026-09-13). */}
            <Button
              variant="outline"
              size="sm"
              onClick={() => setEditing(true)}
              disabled={!item || !canEdit(item.access)}
              title={lockedTitle(item?.access)}
            >
              <Pencil className="size-4" />
              편집
            </Button>
            {/* **자동이 틀리면 고칠 자리가 있어야 한다.** 전에는 「다시 읽기」
                뿐이라 같은 선택을 그대로 반복했다 — 실패한 파일은 손쓸 방법이
                없었다. */}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={!canEdit(item?.access)}
                  title={lockedTitle(item?.access)}
                >
                  <RefreshCw className="size-4" />
                  다시 읽기
                  <ChevronDown className="size-3.5" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-64">
                <DropdownMenuItem onSelect={() => void reparse()}>
                  같은 형식으로 다시
                  {item?.parse_profile_key && (
                    <span className="text-muted-foreground ml-auto text-xs">
                      {item.parse_profile_key}
                    </span>
                  )}
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuLabel className="text-xs font-normal">
                  형식을 골라 읽기
                </DropdownMenuLabel>
                {(formats.data ?? []).map((one) => (
                  <DropdownMenuItem
                    key={one.key}
                    onSelect={() => void reparse(one.key)}
                    disabled={one.key === item?.parse_profile_key}
                  >
                    <span className="truncate">{one.label}</span>
                    <span className="text-muted-foreground ml-auto text-xs">{one.key}</span>
                  </DropdownMenuItem>
                ))}
                {(formats.data?.length ?? 0) === 0 && (
                  <DropdownMenuItem disabled>
                    이 시험 종류에 등록된 형식이 없습니다
                  </DropdownMenuItem>
                )}
                {item?.parse_profile_key && (
                  <>
                    <DropdownMenuSeparator />
                    <DropdownMenuItem onSelect={() => void reparse(null)}>
                      고정 해제 (자동)
                    </DropdownMenuItem>
                  </>
                )}
                {/* **형식이 아니라 종류가 틀린 경우가 있다.** 인장 파일을 DMA
                    로 올린 것은 어떤 형식으로도 안 읽힌다 — 그때 지우고 다시
                    올리게 하면 파일과 시편 연결을 처음부터 다시 한다. */}
                {retypable && (
                  <>
                    <DropdownMenuSeparator />
                    <DropdownMenuLabel className="text-xs font-normal">
                      시험 종류를 바로잡기 (이름도 바뀝니다)
                    </DropdownMenuLabel>
                    {(types.data ?? [])
                      .filter((one) => one.key !== item?.test_type_key)
                      .map((one) => (
                        <DropdownMenuItem
                          key={one.key}
                          onSelect={() => void retype(one.key)}
                        >
                          {one.label}
                          <span className="text-muted-foreground ml-auto text-xs">
                            {one.abbr}
                          </span>
                        </DropdownMenuItem>
                      ))}
                  </>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setRemoving(true)}
              disabled={!canEdit(item?.access)}
              title={lockedTitle(item?.access) ?? '시험 삭제'}
            >
              <Trash2 className="size-4" />
            </Button>
          </>
        }
      />

      {/* **누가 고치나를 누르기 전에 말한다**(ADR 0035). 채택·다시 읽기·치수 채우기도
          이 시험을 고치는 일이다 — 올린 사람과 해석하는 사람이 다르면 그 부서에 편집을 준다. */}
      {item && (
        <div className="mb-3">
          <AccessLine kind="test_run" id={item.id} access={item.access} onChanged={run.reload} />
        </div>
      )}

      <ErrorNotice error={run.error ?? action} className="mb-4" />

      {notice && (
        // **눌렀는지 모르면 또 누른다.** 큐에 들어간 것은 바로 안 보이므로
        // 무엇으로 걸렸는지 한 줄로 말한다.
        <p className="bg-muted/40 mb-4 rounded-md border px-3 py-2 text-sm">{notice}</p>
      )}

      {item && (
        <div className="mb-6 flex flex-wrap items-center gap-2">
          <Badge variant={item.status === 'failed' ? 'destructive' : 'secondary'}>
            {RUN_STATUS_LABEL[item.status] ?? item.status}
          </Badge>
          {/* **실측이 아닌 곡선**(ADR 0096) — 덱 카드에서 복원한 곡선이 실측처럼 쓰였다. 막지 않고
              보인다. 고치기는 「시험 정보 고치기」 의 「곡선 출처」. */}
          {item.curve_origin && item.curve_origin !== 'measured' && (
            <Badge
              variant="outline"
              className="border-amber-500/60 text-amber-700 dark:text-amber-400"
              title="이 시험의 값은 실측이 아닙니다 — 카드 근거 · 덱 머리에 표시됩니다"
            >
              곡선 출처 · {item.curve_origin_label}
            </Badge>
          )}
          {/* **이 시험이 어느 의뢰의 것인지.** 의뢰 상세에서는 보이는데 시험 쪽에서는 보이지
              않으면, 결과를 채택하는 사람이 「이게 그 의뢰 건이었나」 를 모른다(2단계). */}
          {item.commission && (
            <Link
              to={`/commissions/${item.commission.id}`}
              className="hover:text-foreground text-muted-foreground text-xs underline underline-offset-2"
            >
              의뢰 #{item.commission.seq} · {item.commission.title} ({item.commission.item_position + 1}번 항목)
            </Link>
          )}
          {item.specimen_name && (
            <span className="text-muted-foreground font-mono text-xs">
              {item.specimen_name}
            </span>
          )}
          {item.source_filename && (
            <span className="text-muted-foreground text-xs">
              {item.source_filename} · {((item.source_bytes ?? 0) / 1024).toFixed(1)}KB
            </span>
          )}
          {item.row_count != null && (
            <span className="text-muted-foreground text-xs">
              {item.row_count.toLocaleString('ko-KR')}행
            </span>
          )}
        </div>
      )}

      {/* **시험 조건은 탭의 것이 아니라 시험의 것이다.** 탭 안에 두면 원본·처리·
          결과가 저마다 같은 것을 이고 가고, 그 열이 조건+요약값+시편정보로 길어져
          정작 곡선이 눌린다. 밖으로 빼서 왼쪽에 세로로 세운다 — **접지 않아도
          항상 보이고, 탭을 옮겨도 그대로 있다.**

          폭은 해상도로 분기하지 않는다. 왼쪽만 260~320px 로 묶고 **남는 것을
          전부 오른쪽에 준다** — 사람마다 모니터가 다르므로 특정 해상도에 맞춘
          고정 값은 어딘가에서 반드시 어긋난다.

          `lg` 아래(뷰포트 1024 미만)에서는 한 열로 쌓는다. 그 폭에서는 나눠 봐야
          양쪽 다 못 쓴다. */}
      <div className="grid gap-6 lg:grid-cols-[minmax(260px,320px)_minmax(0,1fr)] lg:items-start">
        <div className="space-y-4 lg:sticky lg:top-28">
        {item && definition && <ConditionBlock item={item} fields={definition.conditions} />}
        {item?.parse_error && (
          <div className="border-destructive/40 bg-destructive/5 text-destructive mb-6 rounded-md border p-3 text-sm">
            <p className="font-medium">읽지 못했습니다</p>
            <p className="mt-1">{item.parse_error}</p>
            <p className="mt-2 text-xs opacity-80">
              원본을 내려받아 형식을 확인하세요. <b>「다시 읽기」 를 열면 형식을 골라
              읽을 수 있습니다</b> — 자동으로 고른 것이 틀렸을 때 쓰는 길입니다. 맞는
              형식이 없으면 <b>장비 파일 정의</b>에서 새로 만들고 다시 읽습니다.
            </p>
          </div>
        )}

        {item && (
          <HoldPanel
            runId={item.id}
            holdReason={item.hold_reason}
            heldBy={item.held_by}
            canSteward={Boolean(user?.is_system_admin || user?.is_data_manager)}
            onChanged={run.reload}
          />
        )}

        {item?.note && (
          <div className="bg-muted/40 mb-6 rounded-md border p-3 text-sm">
            {/* 서버가 sha256 으로 잡은 중복 안내가 여기 온다. 실을 곳이 없으면
                서버만 알고 사용자는 끝내 모른다. */}
            <p className="whitespace-pre-wrap">{item.note}</p>
          </div>
        )}

        {item && item.warnings.length > 0 && (
          <div className="mb-6 rounded-md border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
            <p className="flex items-center gap-1.5 font-medium text-amber-700 dark:text-amber-500">
              <AlertTriangle className="size-4" />
              읽기는 했지만 확인이 필요합니다
            </p>
            <ul className="mt-1 list-disc space-y-0.5 pl-5 text-amber-800 dark:text-amber-400">
              {item.warnings.map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
          </div>
        )}
        </div>

        <div className="min-w-0">

        {/* **세로로 이어 붙이지 않는다.** 원본 → 처리 → 결과가 한 화면에 쌓이면,
            처리하는 동안 원본 곡선이 위로 사라지고 결과는 또 아래에 있다. 계획서의
            워크벤치(Data → Process → Stats → Fit → Export)와 같은 구조라, 나중에
            여러 시험을 다루는 워크벤치로 그대로 넓어진다(ADR 0007). */}
        {item && (
          <RunProgress item={item} viscoelastic={isViscoelastic} onGo={setTab} />
        )}

        {item && (
          <Tabs
            value={tab}
            onValueChange={setTab}
            className={
              full
                ? 'bg-background fixed inset-0 z-50 space-y-2 overflow-auto p-4'
                : undefined
            }
          >
            {/* 탭 줄의 오른쪽 끝에 둔다 — 탭을 고르는 손이 이미 그 줄에 있다. */}
            <div className="flex flex-wrap items-center justify-between gap-2">
            <TabsList>
              <TabsTrigger value="source">원본</TabsTrigger>
              <TabsTrigger value="process" disabled={item.status !== 'parsed'}>
                처리
              </TabsTrigger>
              {/* **DMA 일 때만 뜬다.** 점탄성은 온도가 다른 스윕 여럿을 겹치는
                  일이라 인장 시험에는 할 것이 없다 — 눌러 봐야 "겹칠 스윕이
                  없습니다" 만 나오는 탭은 두지 않는다. */}
              {isViscoelastic && (
                <TabsTrigger value="viscoelastic" disabled={item.status !== 'parsed'}>
                  점탄성
                </TabsTrigger>
              )}
              <TabsTrigger value="results" disabled={item.status !== 'parsed'}>
                결과
                {item.result_count > 0 && (
                  <Badge variant="secondary" className="ml-1.5 text-xs">
                    {item.result_count}
                  </Badge>
                )}
              </TabsTrigger>
            </TabsList>

            <Button
              size="sm"
              variant="ghost"
              onClick={() => setFull((now) => !now)}
              aria-label={full ? '전체 화면 나가기' : '전체 화면'}
              title={full ? '나가기 (Esc)' : '이 탭을 화면 전체로 봅니다'}
            >
              {full ? <Minimize2 className="size-4" /> : <Maximize2 className="size-4" />}
              {full ? '나가기' : '전체 화면'}
            </Button>
            </div>

            <TabsContent value="source">
              {/* **곡선을 오른쪽에, 읽는 값을 왼쪽에.** 세로로 쌓으면 곡선을 보다가
                  요약값을 보려고 스크롤을 내리고, 숫자를 확인하고 다시 올라온다 —
                  「장비가 160 이라는데 곡선이 그렇게 보이나」 가 이 화면에서 가장 자주
                  하는 질문인데 둘이 한 화면에 없었다.

                  좁은 화면에서는 한 열로 돌아간다. 그때는 **곡선이 먼저다**(`order`) —
                  무엇을 읽었는지 보고 나서 숫자를 본다. */}
              {/* **바깥이 이미 한 열을 먹었다.** `lg`(1024) 에서 또 나누면
                  양쪽 다 못 쓴다 — 안쪽은 `2xl`(1536) 부터 갈린다. 폭은
                  `minmax` 로 두어 요약값은 300~420 에 묶고 **남는 것은 전부
                  곡선**이 가져간다. */}
              {/* **왼쪽이 비면 한 열, 있으면 왼쪽은 300~420 px**(2026-11-14, VOC 41). 전에는
                  내용과 상관없이 4:6 이라, 요약값이 짧은 굽힘 · 압축에서 40 % 가 비고 곡선은 남은
                  폭의 60 % 만 썼다(사이드바까지 빼면 화면의 1/3). */}
              <div
                className={`grid gap-6 2xl:items-start ${
                  hasSide ? '2xl:grid-cols-[minmax(300px,420px)_minmax(0,1fr)]' : ''
                }`}
              >
                <div className={`order-2 space-y-8 2xl:order-1 ${hasSide ? '' : 'hidden'}`}>
                  {item && item.summary.length > 0 && (
                    <section className="mb-8">
                      <h2 className="mb-1 font-medium">요약값</h2>
                      {/* **나란히 두는 것이 목적이다.** 한 줄씩 평평하게 그리면 같은
                          항복강도가 표의 다른 자리에 떨어져, source 를 나눈 의미가
                          사라진다. 실측: 장비 160.0 MPa vs 우리 249.5 MPa. */}
                      <p className="text-muted-foreground mb-2 text-xs">
                        장비가 계산한 값과 우리가 계산한 값을 같은 줄에 둡니다. 크게 다르면
                        둘 중 하나가 틀린 것인데, <b>어느 쪽인지는 곡선을 봐야 압니다</b> —
                        대개 탄성 구간을 어디로 잡았는지에서 갈립니다.
                      </p>
                      <Table>
                        <TableHeader>
                          <TableRow>
                            <TableHead>항목</TableHead>
                            <TableHead className="text-right">장비</TableHead>
                            <TableHead className="text-right">MatNexus</TableHead>
                            <TableHead className="text-right">차이</TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {pairs.map((pair) => {
                            const notable =
                              pair.differencePercent !== null &&
                              Math.abs(pair.differencePercent) >= NOTABLE_DIFFERENCE
                            return (
                              <TableRow key={pair.key}>
                                <TableCell>
                                  <span className="text-sm">{pair.label}</span>
                                  <p className="text-muted-foreground font-mono text-xs">
                                    {pair.key}
                                  </p>
                                </TableCell>
                                <TableCell className="text-right tabular-nums">
                                  {pair.instrument
                                    ? formatValue(
                                        pair.instrument.value,
                                        pair.instrument.text,
                                        pair.instrument.si_unit,
                                        pair.dimension
                                      )
                                    : '—'}
                                </TableCell>
                                <TableCell className="text-right tabular-nums">
                                  {pair.ours
                                    ? formatValue(
                                        pair.ours.value,
                                        pair.ours.text,
                                        pair.ours.si_unit,
                                        pair.dimension
                                      )
                                    : '—'}
                                </TableCell>
                                <TableCell className="text-right tabular-nums">
                                  {pair.differencePercent === null ? (
                                    <span className="text-muted-foreground">—</span>
                                  ) : (
                                    <span
                                      className={
                                        notable ? 'font-medium text-amber-700 dark:text-amber-500' : ''
                                      }
                                    >
                                      {pair.differencePercent > 0 ? '+' : ''}
                                      {pair.differencePercent.toPrecision(3)}%
                                    </span>
                                  )}
                                </TableCell>
                              </TableRow>
                            )
                          })}
                        </TableBody>
                      </Table>
                    </section>
                  )}

                  {item && Object.keys(item.source_metadata).length > 0 && (
                    <section>
                      <h2 className="mb-2 font-medium">장비가 준 시편 정보</h2>
                      <p className="text-muted-foreground mb-2 text-xs">
                        시험 결과가 아니라 입력값입니다. 시편 실측치를 자동으로 덮어쓰지 않습니다 —
                        사람이 이미 재어 넣은 값을 파일이 조용히 바꾸면 어느 것이 맞는지 알 수
                        없습니다.
                      </p>
                      <dl className="grid grid-cols-2 gap-x-6 gap-y-1 rounded-md border p-3 text-sm sm:grid-cols-3">
                        {Object.entries(item.source_metadata).map(([key, value]) => (
                          <div key={key}>
                            <dt className="text-muted-foreground text-xs">{key}</dt>
                            <dd className="font-mono text-xs">{value}</dd>
                          </div>
                        ))}
                      </dl>
                    </section>
                  )}
                </div>

                {/* **머리글이 맨 위를 차지한다.** `top-4` 로 두면 곡선 윗부분이
                    그 아래로 기어들어 축 라벨이 잘린다 — 머리글 높이만큼 내린다. */}
                <div className="order-1 2xl:order-2 2xl:sticky 2xl:top-28">
                  {item?.status === 'parsed' && (
                    <section className="mb-8">
                      <h2 className="mb-2 font-medium">곡선</h2>

                      {/* **종류 → 벌 → 축** 으로 좁혀 들어간다. 한 줄에 8개를 늘어놓으면
                          무엇이 같은 종류의 반복이고 무엇이 성격이 다른 곡선인지 구분이 안 된다. */}
                      <div className="mb-3 space-y-1">
                        {families.length > 1 && (
                          <div className="flex flex-wrap items-center gap-1 text-xs">
                            <span className="text-muted-foreground w-12 shrink-0">종류</span>
                            {families.map((family) => (
                              <Button
                                key={family.name}
                                size="sm"
                                variant={activeFamily?.name === family.name ? 'default' : 'outline'}
                                onClick={() => {
                                  setFamilyName(family.name)
                                  // 종류를 바꾸면 벌 선택은 처음으로. 안 그러면 다른 종류의
                                  // 키가 남아 첫 벌로 조용히 되돌아간 것처럼 보인다.
                                  setCurveKey(null)
                                }}
                              >
                                {family.name}
                                <span className="ml-1 opacity-70">
                                  {family.kind === 'derived' ? '처리결과' : '측정'}
                                  {family.items.length > 1 && ` ${family.items.length}벌`}
                                </span>
                              </Button>
                            ))}
                          </div>
                        )}

                        {/* 그 종류가 여러 벌일 때만. 한 벌뿐이면 고를 것이 없다. */}
                        {(activeFamily?.items.length ?? 0) > 1 && (
                          <div className="flex flex-wrap items-center gap-1 text-xs">
                            <span className="text-muted-foreground w-12 shrink-0">구간</span>
                            {activeFamily?.items.map((curveItem) => (
                              <Button
                                key={curveItem.key}
                                size="sm"
                                variant={activeCurve?.key === curveItem.key ? 'default' : 'outline'}
                                onClick={() => setCurveKey(curveItem.key)}
                                title={`${curveItem.row_count}행 · ${curveItem.channels.join(', ')}`}
                              >
                                {/* 종류 이름을 뗀 나머지 — `- 3` 처럼 구간만 보인다. */}
                                {memberLabel(curveItem, activeFamily.name)}
                              </Button>
                            ))}
                          </div>
                        )}

                        {/* **X 도 고를 수 있어야 한다.** 처리결과 곡선은 열이 12개다 —
                            주파수-저장탄성률로 볼지, 온도-이동인자로 볼지는 그때그때 다르다.
                            X 가 첫 채널로 고정돼 있던 때는 볼 수 없는 조합이 대부분이었다. */}
                        {(['x', 'y'] as const).map((axis) => (
                          <div key={axis} className="flex flex-wrap items-center gap-1 text-xs">
                            <span className="text-muted-foreground w-12 shrink-0">
                              {axis === 'x' ? 'X축' : 'Y축'}
                            </span>
                            {axisOptions.map((channel) => (
                              <Button
                                key={channel.key}
                                size="sm"
                                variant={axes?.[axis] === channel.key ? 'default' : 'outline'}
                                onClick={() =>
                                  setAxes((current) =>
                                    current ? { ...current, [axis]: channel.key } : current,
                                  )
                                }
                                disabled={axes?.[axis === 'x' ? 'y' : 'x'] === channel.key}
                              >
                                {channel.label}
                              </Button>
                            ))}
                          </div>
                        ))}
                      </div>

                      <ErrorNotice error={curve.error} className="mb-2" />

                      <CurveChart
                        points={points}
                        xLabel={axisLabel(
                          xChannel?.label ?? '',
                          xChannel?.si_unit,
                          xChannel?.dimension,
                        )}
                        yLabel={axisLabel(
                          yChannel?.label ?? '',
                          yChannel?.si_unit,
                          yChannel?.dimension,
                        )}
                      />
                      {curve.data && (
                        <p className="text-muted-foreground mt-2 text-xs">
                          원본 {curve.data.row_count.toLocaleString('ko-KR')}행 중{' '}
                          {curve.data.returned}점을 표시합니다 — 모양을 지키면서 줄였습니다(LTTB).
                        </p>
                      )}
                    </section>
                  )}
                </div>
              </div>
            </TabsContent>

            <TabsContent value="process">
              {activeCurve ? (
                <ProcessingPanel
                  testRunId={item.id}
                  testTypeKey={item.test_type_key}
                  curveKey={activeCurve.key}
                  sourceColumns={activeCurve.channels}
                  /* 변수 목록이 `displacement` 를 '변위 (m)' 로 읽게 한다. */
                  sourceChannels={channels}
                  managedWorkspaces={managed}
                  // 「이 단계 그대로 여러 건에」 가 형제를 찾는 데 쓴다.
                  materialId={item.material_id}
                  onSaved={run.reload}
                />
              ) : (
                <p className="text-muted-foreground py-12 text-center text-sm">
                  처리할 곡선이 없습니다.
                </p>
              )}
            </TabsContent>

            {isViscoelastic && (
              <TabsContent value="viscoelastic">
                <ViscoelasticPanel
                  testRunId={item.id}
                  materialId={item.material_id ?? undefined}
                  onChanged={run.reload}
                  access={item.access}
                />
              </TabsContent>
            )}

            <TabsContent value="results">
              <ResultsPanel testRunId={item.id} onAdoptChange={run.reload} access={item.access} />
              {/* **이 시험이 낸 것을 한 자리에서 본다.** 점탄성은 다른 탭에서
                  만들어지고 여기 결과를 안 남기는데, 그 사실을 아무도 안 말해 줘서
                  통째로 건너뛴 채 재료에서 물성이 비었다고 여기는 일이 생겼다.
                  만드는 자리는 그대로 두고 보이는 자리만 모은다. */}
              {isViscoelastic && (
                <ViscoelasticSummary
                  testRunId={item.id}
                  fitCount={item.prony_fit_count}
                  onGo={() => setTab('viscoelastic')}
                />
              )}
            </TabsContent>
          </Tabs>
        )}
        </div>
      </div>
    </div>
  )
}

/**
 * 시험 조건과 시험 메타.
 *
 * **넣기는 하는데 볼 데가 없었다.** 업로드 창이 시험 온도·속도·예하중·센서 종류·
 * 시편 규격·시험 그룹을 받아 저장하고, `conditions` 는 API 응답에도 실려 있는데,
 * 상세 화면이 그리지 않아 입력한 사람도 다시 못 봤다. 조건을 모르는 곡선은
 * 비교할 수 없다 — 200℃에서 잰 것과 상온 것이 같은 표에 서면 그 차이는 산포로
 * 읽힌다.
 *
 * 비어 있으면 통째로 감춘다. 값이 하나도 없는 표는 화면만 차지하고, "이 시험은
 * 조건을 안 적었다" 는 사실은 빈 표보다 없는 것이 더 분명하다.
 */
/**
 * 진행 띠 — **이 시험이 무엇을 냈고 무엇이 남았나.**
 *
 * 무엇이 남았는지 **정하는 것은 `progress.ts`** 다. 여기서는 그리기만 한다 —
 * 판단을 화면 안 삼항 연산자로 두면 시험이 못 문다.
 *
 * **말만 하지 않는다.** 각 칸이 해당 탭으로 데려간다 — 「채택하러 가기」 를 읽고
 * 사람이 탭을 다시 찾아야 하면 그 안내는 절반만 한 것이다.
 */
function RunProgress({
  item,
  viscoelastic,
  onGo,
}: {
  item: TestRunDetail
  viscoelastic: boolean
  onGo: (tab: string) => void
}) {
  const steps = runProgress({
    status: item.status,
    resultCount: item.result_count,
    adopted: item.adopted_result_id != null,
    curveCount: item.curves.length,
    viscoelastic,
    masterCurveCount: item.master_curve_count,
    pronyFitCount: item.prony_fit_count,
  })
  if (steps.length === 0) return null

  return (
    <div className="mb-4 rounded-md border p-3" aria-label="진행">
      <div className="flex flex-wrap items-stretch gap-2">
        {steps.map((step) => (
          <div key={step.key} className="min-w-56 flex-1 rounded-md border p-2">
            <p className="flex items-center gap-1.5 text-xs font-medium">
              {step.done ? (
                <Check className="size-3.5 text-emerald-600" />
              ) : (
                <Circle className="text-muted-foreground size-3.5" />
              )}
              {step.title}
            </p>
            <p className="text-muted-foreground mt-0.5 text-xs">{step.now}</p>
            {step.go && (
              <Button
                size="sm"
                variant="ghost"
                className="mt-1 h-6 px-1.5 text-xs"
                onClick={() => onGo(step.go!.tab)}
              >
                {step.go.label}
              </Button>
            )}
          </div>
        ))}
      </div>
      {/* **둘을 한 줄로 읽지 않게 한다.** 이어진 절차로 보이면 「점탄성을 했는데
          왜 결과가 비었지」 가 된다. */}
      {viscoelastic && (
        <p className="text-muted-foreground mt-2 text-xs">
          <b>두 경로는 선행 관계가 없습니다.</b> 값 내기는 곡선 하나에서 얻은 값(Tg·선형구간
          탄성률 등)을 채택해 재료 통계에 싣고, 점탄성은 온도를 가로질러 겹친 마스터커브에서
          계수를 얻어 물성 카드로 내보냅니다. 필요한 경로만 수행하면 됩니다.
        </p>
      )}
    </div>
  )
}

/** 치수가 **어디서 왔는가.** 정본은 서버의 `Size.source` 다. */
const DIMENSION_SOURCE: Record<string, string> = {
  run: '이 시험이 잰 값',
  measured: '시편에 적힌 값',
  nominal: '규격 공칭',
}

function ConditionBlock({
  item,
  fields,
}: {
  item: TestRunDetail
  fields: TestConditionField[]
}) {
  /**
   * 이 시험이 쓰는 시편 치수.
   *
   * 실사용에서 나왔다 — *"시험에서 잰 두께, 폭은 어디서 확인할 수 있어?"*.
   * 값은 파싱이 시험에 담고 있었지만(v1.118.0) 볼 데가 처리 화면뿐이었고,
   * 원본 메타에는 `specimen_thickness_a0 / 0.986` 같은 **원시 글자**로만 있었다.
   *
   * 여기 두는 이유는 「시편 규격」 이 여기 있는 이유와 같다 — 곡선을 보는
   * 자리에서 "이게 어떤 시편이었나" 를 알아야 한다. 그리고 치수는 이제 **그
   * 시험의 값**이라 조건과 나란히 서는 것이 맞다.
   */
  const dimensions = useResource(() => testsApi.instrumentDimensions(item.id), [item.id])
  const sized = (dimensions.data?.items ?? []).filter((one) => one.run_m != null)

  const filled = fields.filter((field) => item.conditions[field.key] != null)
  const meta: [string, string][] = [
    ['시험일시', item.tested_at ? new Date(item.tested_at).toLocaleString('ko-KR') : ''],
    ['시험자', item.operator ?? ''],
    ['장비', item.instrument ?? ''],
    ['사업부', item.division ?? ''],
  ]
  const filledMeta = meta.filter(([, value]) => value !== '')
  if (
    filled.length === 0 &&
    filledMeta.length === 0 &&
    sized.length === 0 &&
    !item.specimen_standard
  )
    return null

  return (
    <section className="mb-6 rounded-md border p-4">
      <h2 className="mb-3 text-sm font-medium">시험 조건</h2>
      {/* **한 줄에 하나다.** 왼쪽 열은 260~320px 뿐이라 둘씩 넣으면 라벨이
          줄바꿈되거나 잘린다 — 「인장속도」 가 「인장」 으로 보이면 값이 무엇의
          값인지 알 수 없다. 좁은 자리에 많이 넣는 것보다 **읽히는 것**이 먼저다. */}
      <dl className="space-y-2 text-sm">
        {/* **시편의 값이지 시험의 값이 아니다.** 그래도 여기 보여 준다 — 곡선을
            보는 자리에서 "이게 어떤 시편이었나" 를 알아야 하고, 다른 규격끼리
            연신율을 견주면 그 차이는 재료가 아니라 시편의 것이다. */}
        {item.specimen_standard && (
          <div className="flex items-baseline justify-between gap-3">
            <dt className="text-muted-foreground shrink-0 text-xs">시편 규격</dt>
            <dd className="text-right">{item.specimen_standard}</dd>
          </div>
        )}
        {filled.map((field) => (
          <div key={field.key} className="flex items-baseline justify-between gap-3">
            <dt className="text-muted-foreground shrink-0 text-xs">{field.label}</dt>
            <dd className="text-right tabular-nums">
              {/* **저장은 SI, 화면은 실무 단위.** 온도를 298.15 K 로 보여 주면
                  아무도 25℃ 인 줄 모른다. */}
              {/* `formatValue(value, text, siUnit, dimension)` — 인자가 넷이다.
                  셋으로 부르면 단위 자리에 dimension 이 들어가는데, 타입이 전부
                  `string | null` 이라 컴파일러가 안 잡는다(실제로 그렇게 썼다). */}
              {field.si_unit
                ? formatValue(
                    Number(item.conditions[field.key]),
                    null,
                    field.si_unit,
                    field.dimension
                  )
                : String(item.conditions[field.key])}
            </dd>
          </div>
        ))}
        {filledMeta.map(([label, value]) => (
          <div key={label} className="flex items-baseline justify-between gap-3">
            <dt className="text-muted-foreground shrink-0 text-xs">{label}</dt>
            <dd className="text-right">{value}</dd>
          </div>
        ))}
      </dl>

      {/* **조건과 섞지 않는다.**
       *
       * 실사용에서 나왔다 — *"시험 조건이면 시험종류 정의에서 정의해서 넣어야
       * 하는 거 아냐?"*. 맞다. 위 표의 계약은 **시험 종류가 선언한 것**인데,
       * 두께·폭은 **시편 규격**이 선언한다(ADR 0010 — 평판은 폭·두께, 환봉은
       * 직경). 선언한 곳이 다르므로 같은 표에 섞으면 사람은 두께도 시험 종류에서
       * 정하는 줄 안다.
       *
       * 선언을 시험 종류로 옮기지는 않는다. 그러면 같은 것을 규격도 정하고 시험
       * 종류도 정하게 되고, 둘이 어긋날 때 답이 없다 — `grade` 를 「재료 속성」
       * 에서 뺀 것과 같은 이유다. 기하는 규격이 정하는 것이 맞다.
       *
       * 그래도 **같은 자리에 붙여 둔다.** 곡선을 보는 사람에게는 "이 시험이
       * 무엇으로 돌았나" 가 한 덩어리다. */}
      {sized.length > 0 && (
        <div className="mt-4 border-t pt-3">
          <h3 className="text-muted-foreground mb-2 text-xs">
            이 시험이 쓴 시편 치수 <span className="opacity-70">— 시편 규격이 정한 칸</span>
          </h3>
          <dl className="space-y-2 text-sm">
            {sized.map((one) => (
              <div
                key={one.field}
                className="flex items-baseline justify-between gap-3"
              >
                <dt className="text-muted-foreground shrink-0 text-xs">
                  {one.label}
                  {one.symbol && <span className="ml-1 opacity-60">{one.symbol}</span>}
                </dt>
                <dd className="text-right tabular-nums">
                  {formatValue(one.run_m ?? 0, null, 'm', 'length')}
                  {one.source && DIMENSION_SOURCE[one.source] && (
                    <span
                      className={`ml-1 text-xs ${
                        one.source === 'run'
                          ? 'text-muted-foreground'
                          : 'text-amber-700 dark:text-amber-500'
                      }`}
                    >
                      ({DIMENSION_SOURCE[one.source]})
                    </span>
                  )}
                </dd>
              </div>
            ))}
          </dl>
        </div>
      )}
    </section>
  )
}
