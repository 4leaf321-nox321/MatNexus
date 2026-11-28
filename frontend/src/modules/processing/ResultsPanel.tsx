/**
 * 처리 결과 목록 — 시도들과 **그중 채택된 하나.**
 *
 * ## 왜 채택이 필요한가
 *
 * 탄성계수를 회귀로도 재 보고 현으로도 재 보고, 네킹 후보로 잘라도 보는 것이
 * 정상 작업이다. 그래서 결과는 여러 벌 쌓인다. 그런데 통계·비교·내보내기는
 * **시험당 값 하나**가 필요하다. 저장된 것이 전부 동등하면 "이 시험의
 * 항복강도는 얼마인가" 에 답할 수가 없다(ADR 0007).
 *
 * 그렇다고 "저장 = 확정" 으로 하면 시행착오를 남길 수 없어 방법 간 비교가
 * 불가능해지고, "최신이 곧 대표" 로 하면 실험 삼아 마지막에 돌린 것이 대표가
 * 된다 — 조용히 틀리는 그 계열이다.
 *
 * ## 이 화면이 답해야 하는 것
 *
 * "이 값이 무엇으로 나왔나." 그래서 채택된 결과의 **단계와 근거**를 펼쳐 볼 수
 * 있어야 한다. 결과는 그때의 단계를 통째로 스냅샷하고 있으므로, 레시피가
 * 나중에 바뀌어도 여기 적힌 것은 그대로다.
 */

import { useMemo, useState } from 'react'
import { Check, ChevronDown, ChevronRight, Star, Trash2 } from 'lucide-react'

import { processingApi } from '@/modules/processing/api'
import { CurveChart } from '@/modules/tests/CurveChart'
import { axisLabel, formatScalar, toDisplay } from '@/shared/units'
import type { ProcessingResult } from '@/modules/processing/api'
import { ConfirmDialog } from '@/shared/components/ConfirmDialog'
import { WarningList } from '@/shared/components/WarningList'
import { ErrorNotice } from '@/shared/components/ErrorNotice'
import { Badge } from '@/shared/components/ui/badge'
import { Button } from '@/shared/components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/shared/components/ui/select'
import { useResource } from '@/shared/hooks/useResource'
import { canEdit, lockedTitle } from '@/modules/ownership/access'
import type { EditAccess } from '@/modules/ownership/api'

/** 서버가 낡은 까닭을 싣는 경고 줄의 이름(`shared/result_staleness.LABEL`). */
const STALE_LABEL = '낡은 결과'

const when = (iso: string) =>
  new Date(iso).toLocaleString('ko-KR', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })

interface Props {
  testRunId: string
  /** 채택이 바뀌면 요약값 표가 달라진다 — 상위가 다시 읽게 알린다. */
  onAdoptChange?: () => void
  /** 그 시험을 이 사람이 고칠 수 있나 — 채택 단추를 끌지(시험의 `access`). */
  access?: EditAccess | null
}

export function ResultsPanel({ testRunId, onAdoptChange, access }: Props) {
  // **고칠 수 없으면 단추를 끄고 까닭을 말한다**(2026-11-28 전반 점검) — 서버는 막는데(require_edit)
  // 단추가 서 있어, 남의 자료를 보는 사람이 눌러 보고 403 을 받은 뒤에야 규칙을 알았다.
  const editable = canEdit(access)
  const results = useResource(() => processingApi.results(testRunId), [testRunId])
  const [error, setError] = useState<Error | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const rows = results.data ?? []

  /**
   * **채택이 진응력 없는 결과에 걸려 있는가.**
   *
   * 실측: 단계를 고쳐 다시 처리해 놓고 채택을 안 옮겨서, CAE 카드 탭에서
   * "strain_true_plastic 열이 없습니다" 를 봤다. 목록에는 '4단계 · 18행' 과
   * '5단계 · 18행' 이 나란히 있어 어느 쪽이 그 열을 가졌는지 알 수가 없었다.
   * 고르는 자리에서 안 보이면 세 화면 뒤에서 오류로 만난다.
   */
  const adopted = rows.find((item) => item.is_adopted)
  const trueStressElsewhere =
    adopted !== undefined &&
    !adopted.columns.includes('stress_true') &&
    rows.some((item) => !item.is_adopted && item.columns.includes('stress_true'))

  /**
   * **아무 결과에도 진응력이 없다.** 위의 경고는 「다른 결과에는 있는데 이걸
   * 채택했다」 를 짚는데, 하나도 없으면 아무 말도 안 했다.
   *
   * 실측(개발 DB, 2026-09-11): 채택된 시험 52건 중 **33건**이 진응력 열 없이
   * 채택돼 있었다. 전부 레시피를 저장하지 않고 즉석으로 조립한 단계에서 나왔다.
   * 그 재료는 CAE 카드를 못 만드는데, 그 사실은 **세 화면 건너 카드 탭**에서
   * 「strain_true_plastic 열이 없습니다」 로 드러난다 — 그때는 다시 처리하는 것
   * 말고 방법이 없다(결과는 불변이다).
   */
  const noTrueStressAnywhere =
    rows.length > 0 && rows.every((item) => !item.columns.includes('stress_true'))

  /**
   * 지울 것. **확인을 거친다** — 되돌릴 수 없고, 그 값이 이미 보고서에 실렸을
   * 수 있다.
   */
  const [removing, setRemoving] = useState<ProcessingResult | null>(null)
  /** 경고가 있는 결과를 채택하려는 중 — 경고를 보이고 확인을 받는다(2026-11-14). */
  const [confirming, setConfirming] = useState<ProcessingResult | null>(null)

  async function remove(item: ProcessingResult) {
    setBusy(true)
    setError(null)
    try {
      await processingApi.removeResult(item.id)
      setRemoving(null)
      if (open === item.id) setOpen(null)
      results.reload()
      // 채택된 것은 서버가 막으므로 여기 오면 대표는 안 바뀐다. 그래도
      // 알려 준다 — 목록 수가 달라진 것을 위쪽 요약도 알아야 한다.
      onAdoptChange?.()
    } catch (caught) {
      setError(caught instanceof Error ? caught : new Error('지우지 못했습니다.'))
    } finally {
      setBusy(false)
    }
  }

  async function toggle(item: ProcessingResult, confirmed = false) {
    // **경고가 있으면 먼저 보인다.** 서버도 확인 없이는 409 로 막는다 — 여기서 묻는 것은 그
    // 409 를 사람이 읽을 수 있는 대화로 바꾸는 것이다.
    if (!item.is_adopted && !confirmed && (item.warnings?.length ?? 0) > 0) {
      setConfirming(item)
      return
    }
    setBusy(true)
    setError(null)
    try {
      if (item.is_adopted) await processingApi.unadopt(item.id)
      else await processingApi.adopt(item.id, confirmed)
      setConfirming(null)
      results.reload()
      onAdoptChange?.()
    } catch (caught) {
      setError(caught instanceof Error ? caught : new Error('바꾸지 못했습니다.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section>
      <ErrorNotice error={results.error ?? error} className="mb-3" />

      {noTrueStressAnywhere && (
        <div className="mb-3 rounded-md border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
          <b>진응력 열을 가진 결과가 하나도 없습니다.</b> 이대로 채택하면 이 시험
          으로는 <b>CAE 카드를 만들 수 없습니다</b> — 그 사실은 카드 탭에서야
          드러나고, 그때는 다시 처리하는 것 말고 방법이 없습니다(결과는 바뀌지
          않습니다). <b>처리</b> 탭에서 <b>진응력·진소성변형률</b> 단계를 넣고
          다시 저장하세요.
        </div>
      )}

      {trueStressElsewhere && (
        <div className="mb-3 rounded-md border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
          <b>채택된 결과에 진응력 열이 없습니다.</b> 아래에 진응력을 포함한 결과가
          따로 있습니다 — 그것을 채택해야 CAE 카드를 만들 수 있습니다. 다시 처리만
          하고 채택을 옮기지 않으면 예전 결과가 그대로 쓰입니다.
        </div>
      )}

      {/* **이 탭이 무엇을 담는지 먼저 말한다.** 이름이 「결과」 라서 사람은 이
          시험이 낸 모든 것을 여기서 찾는데, 실제로는 **곡선 하나에서 나온 값**만
          온다 — 온도를 가로질러 겹치는 점탄성은 「점탄성」 탭에 따로 산다. */}
      <p className="text-muted-foreground mb-3 rounded-md border p-3 text-sm">
        <b>곡선 하나에서 나온 값</b>이 여기 쌓입니다(Tg·강도·선형구간 탄성률 …). 여러 벌
        만들어 견주고 <b>하나를 채택</b>하면 그것이 이 시험의 값이 되어 <b>재료의 물성
        표(통계)</b> 에 실립니다. 온도를 가로질러 겹치는 일은 「점탄성」 탭에 따로 있으며,
        두 경로는 선행 관계가 없습니다.
      </p>

      {!results.loading && rows.length === 0 ? (
        <div className="text-muted-foreground rounded-md border py-12 text-center text-sm">
          저장된 처리 결과가 없습니다.
          <p className="mx-auto mt-2 max-w-md text-xs">
            <b>처리</b> 탭에서 단계를 돌려 보고 결과를 저장하세요. 저장된 결과 중
            하나를 <b>채택</b>하면 그 값이 이 시험의 물성이 되고, 요약값 표에
            장비 값과 나란히 섭니다.
          </p>
        </div>
      ) : (
        <div className="space-y-2">
          {rows.map((item) => {
            const expanded = open === item.id
            return (
              <div
                key={item.id}
                className={`rounded-md border ${item.is_adopted ? 'border-emerald-500/50' : ''}`}
              >
                <div className="flex flex-wrap items-center gap-2 px-3 py-2">
                  <button
                    type="button"
                    className="text-muted-foreground"
                    onClick={() => setOpen(expanded ? null : item.id)}
                    aria-label={expanded ? '접기' : '펼치기'}
                  >
                    {expanded ? (
                      <ChevronDown className="size-4" />
                    ) : (
                      <ChevronRight className="size-4" />
                    )}
                  </button>
                  {item.is_adopted && (
                    <Badge className="gap-1 bg-emerald-600 hover:bg-emerald-600">
                      <Star className="size-3" />
                      채택됨
                    </Badge>
                  )}
                  {/* **낡은 결과** — 원본을 바꾼 뒤의 결과가 아니거나, 처리할 때 쓴 시편 치수가
                      지금과 다르다(2026-11-15). 결과는 불변이라 지우지 않고 표시만 한다. 다시
                      돌릴지는 사람이 정하고, 채택할 때는 확인을 받는다. 까닭은 서버가 경고 줄
                      (「낡은 결과」)로 준다. */}
                  {item.stale && (
                    <Badge
                      variant="outline"
                      className="border-amber-500/60 text-amber-700 dark:text-amber-400"
                      title={
                        (item.warnings ?? [])
                          .filter((one) => one.label === STALE_LABEL)
                          .map((one) => one.message)
                          .join('\n') ||
                        '이 결과를 만든 뒤 원본 파일이나 시편 치수가 바뀌었습니다. 다시 처리하세요.'
                      }
                    >
                      낡은 결과
                    </Badge>
                  )}
                  {/* **부분 결과**(2026-10-22) — 실패한 단계가 있었다. 나온 값은 맞지만 다 나오지는
                      않았다 — 채택하기 전에 무엇이 빠졌는지 보이게 한다. */}
                  {(item.failures?.length ?? 0) > 0 && (
                    <Badge
                      variant="outline"
                      className="border-amber-500/60 text-amber-700 dark:text-amber-400"
                      title={item.failures?.map((one) => one.message).join('\n')}
                    >
                      부분 결과 · 실패 {item.failures?.length}단계
                    </Badge>
                  )}
                  {(item.warnings?.length ?? 0) > 0 && (
                    <Badge
                      variant="outline"
                      className="border-amber-500/60 text-amber-700 dark:text-amber-400"
                      title={item.warnings?.map((one) => one.message).join('\n')}
                    >
                      경고 {item.warnings?.length}
                    </Badge>
                  )}
                  <span className="text-muted-foreground text-xs">
                    {when(item.created_at)}
                  </span>
                  <span className="text-muted-foreground text-xs">
                    {item.steps.length}단계 · {item.row_count.toLocaleString('ko-KR')}행
                  </span>
                  {/* **고르는 자리에서 보여야 한다.** '4단계' 와 '5단계' 만으로는
                      어느 쪽이 CAE 카드를 만들 수 있는지 알 수 없다. */}
                  {item.columns.includes('stress_true') && (
                    <Badge variant="outline" className="text-xs">
                      진응력 포함
                    </Badge>
                  )}
                  {item.recipe_label && (
                    <Badge
                      variant="outline"
                      className="text-xs"
                      title={item.steps_hash ? `단계 지문 ${item.steps_hash.slice(0, 12)}` : undefined}
                    >
                      {item.recipe_label}
                      {/* 몇 번째 판으로 돌렸나(2026-11-14, VOC 45) — 옛 결과는 모름이라 안 적는다. */}
                      {item.recipe_revision ? ` · ${item.recipe_revision}판` : ''}
                    </Badge>
                  )}

                  <div className="ml-auto flex items-center gap-3">
                    {/* 목록 줄에서 핵심 값이 바로 보여야 비교가 된다. */}
                    {item.scalars
                      .filter((s) => ['youngs_modulus', 'proof_stress'].includes(s.key))
                      .map((scalar) => (
                        <span key={scalar.key} className="font-mono text-xs">
                          {scalar.key === 'youngs_modulus' ? 'E' : 'YS'}{' '}
                          {formatScalar(scalar.value, scalar.si_unit, scalar.dimension)}
                        </span>
                      ))}
                    <Button
                      size="sm"
                      variant={item.is_adopted ? 'outline' : 'default'}
                      disabled={busy || !editable}
                      title={lockedTitle(access)}
                      onClick={() => toggle(item)}
                    >
                      {item.is_adopted ? '채택 거두기' : <><Check className="size-3.5" />채택</>}
                    </Button>
                    {/* **채택된 것에는 안 보인다.** 서버도 막지만, 누를 수 있게
                        두면 사람은 눌러 보고 거절당한 뒤에야 규칙을 안다. */}
                    {!item.is_adopted && (
                      <Button
                        size="sm"
                        variant="ghost"
                        className="text-muted-foreground hover:text-destructive"
                        disabled={busy}
                        aria-label="이 결과 삭제"
                        onClick={() => setRemoving(item)}
                      >
                        <Trash2 className="size-3.5" />
                      </Button>
                    )}
                  </div>
                </div>

                {expanded && (
                  // 왼쪽(읽는 값)은 300~420 px, 나머지는 곡선(2026-11-14, VOC 41) — 4:6 이면 값
                  // 몇 개에 40 % 를 내주고 곡선이 좁았다. 시험 상세 원본 탭과 같다.
                  <div className="grid gap-4 border-t px-3 py-3 2xl:grid-cols-[minmax(300px,420px)_minmax(0,1fr)] 2xl:items-start">
                    {/* **곡선을 오른쪽에, 읽는 값을 왼쪽에.** 채택은 이 곡선을
                        물성으로 삼는 결정인데, 세로로 쌓으면 곡선을 보고 스크롤을
                        내려 숫자를 보고 다시 올라와야 한다 — 「이 곡선에서 이 값이
                        나오는 게 맞나」 가 채택 직전에 하는 질문이다.

                        좁은 화면에서는 한 열로 돌아가고 그때는 **곡선이 먼저다**
                        (`order`) — 무엇을 계산했는지 보고 나서 숫자를 본다. */}
                    <div className="order-2 space-y-3 2xl:order-1">
                      {/* 칸이 좁아 두 열이면 한 줄에 하나꼴로 늘어졌다. 값은
                          짧고(숫자+단위) 이름도 짧아 셋이 들어간다. */}
                      {item.scalars.length > 0 && (
                        <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
                          {item.scalars.map((scalar) => (
                            <div key={scalar.key} className="rounded-md border px-2 py-1.5">
                              <div className="text-muted-foreground text-xs">{scalar.label}</div>
                              <div className="font-mono text-xs">
                                {formatScalar(scalar.value, scalar.si_unit, scalar.dimension)}
                              </div>
                            </div>
                          ))}
                        </div>
                      )}

                      <WarningList items={item.warnings ?? []} className="mb-3" />
                      {/* **이 값이 무엇으로 나왔나.** 스냅샷이라 레시피가 나중에
                          바뀌어도 여기 적힌 것은 그대로다. */}
                      <ol className="space-y-1.5">
                        {item.stages.map((stage, index) => (
                          <li key={`${stage.plugin}-${index}`} className="text-xs">
                            <span className="text-muted-foreground font-mono">
                              {index + 1}.
                            </span>{' '}
                            <span className="font-medium">{stage.label}</span>
                            <span className="text-muted-foreground ml-1 font-mono">
                              v{stage.version}
                            </span>
                            {stage.notes.map((note) => (
                              <p key={note} className="text-muted-foreground ml-4 border-l pl-2">
                                {note}
                              </p>
                            ))}
                          </li>
                        ))}
                      </ol>
                    </div>

                    <div className="order-1 2xl:order-2 2xl:sticky 2xl:top-28">
                      <ResultCurve resultId={item.id} />
                    </div>
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}

      <p className="text-muted-foreground mt-4 text-xs">
        결과는 <b>바뀌지 않습니다.</b> 단계를 고쳐 다시 저장하면 새 결과가 생기고,
        예전 결과는 그때의 단계를 그대로 갖고 있습니다. <b>채택</b>은 그중 무엇이
        이 시험의 물성인지를 정하는 것이고, 채택된 값만 요약값 표·통계·내보내기로
        갑니다. 견주려고 돌린 시도는 <b>지울 수 있습니다</b> — 채택된 것과 반복
        시편 통계 · 묶음(글로벌 피팅)의 근거로 실린 것은 지워지지 않습니다.
      </p>

      <ConfirmDialog
        open={confirming !== null}
        title="경고를 확인하고 채택할까요?"
        busy={busy}
        confirmLabel="확인하고 채택"
        undoable="채택은 언제든 거두거나 다른 결과로 바꿀 수 있습니다."
        body={
          confirming && (
            <>
              <WarningList items={confirming.warnings ?? []} />
              <p className="mt-2">
                채택하면 이 값이 요약값 · 통계 · 카드로 갑니다. 경고는 결과와 카드 근거에
                그대로 남습니다.
              </p>
            </>
          )
        }
        onConfirm={() => confirming && toggle(confirming, true)}
        onClose={() => setConfirming(null)}
      />

      {/* **무엇이 사라지는지 적는다.** 「정말 지울까요」 만으로는 사람이 어느
          줄을 눌렀는지 확인할 수 없다 — 결과는 되살릴 데가 없다. */}
      <ConfirmDialog
        open={removing !== null}
        title="이 처리 결과를 지울까요?"
        busy={busy}
        body={
          removing && (
            <>
              <b>
                {removing.steps.length}단계 · {removing.row_count.toLocaleString('ko-KR')}행
              </b>
              {removing.recipe_label ? ` · ${removing.recipe_label}` : ''} 결과가
              사라집니다. <b>되돌릴 수 없습니다</b> — 결과에는 휴지통이 없습니다.
              {removing.scalars.length > 0 && (
                <span className="mt-1 block">
                  이 결과가 든 값:{' '}
                  {removing.scalars
                    .slice(0, 4)
                    .map((one) => one.label)
                    .join(' · ')}
                  {removing.scalars.length > 4 ? ' …' : ''}
                </span>
              )}
            </>
          )
        }
        onConfirm={() => removing && remove(removing)}
        onClose={() => setRemoving(null)}
      />
    </section>
  )
}

/**
 * 저장된 결과의 곡선.
 *
 * **처리 탭에서는 보이던 그림이 결과 탭에서는 없었다.** 값과 근거만 있고 곡선은
 * 파일에 있었다 — 처리한 사람이 정작 자기가 저장한 곡선을 볼 수 없었다. 채택은
 * "이 곡선을 이 시험의 물성으로 삼는다" 는 결정인데, 그 곡선을 안 보고 눌러야
 * 했다.
 *
 * **축 목록이 곧 레시피가 한 일이다.** 진응력 축이 목록에 없다면 레시피에
 * '진응력·진소성변형률' 단계가 없는 것이다. 그래서 없을 때는 그 사실을 적는다 —
 * 빈 선택지를 보고 스스로 알아내야 하면 그건 알려 준 것이 아니다.
 *
 * **공칭 축에서는 탄성 구간까지 그린다**(2026-10-03 운영 지적). 진응력 단계가 항복 앞의
 * 점을 모든 열에서 버려서 곡선이 항복점에서 시작했고, 채택 직전에 「E 를 제대로 잡았나」
 * 를 볼 수 없었다. 서버가 자르기 전 공칭 곡선 · 탄성 직선 · 오프셋 선 · 항복점을 함께
 * 주면 뒤에 깐다(ADR 0053). 이 기능 전에 저장한 결과는 서버가 다시 돌린 참고 곡선이라
 * 점선으로 그리고 그렇다고 적는다.
 *
 * **채택 검토대도 이 그림을 그대로 쓴다**(ADR 0058) — 한 건을 자세히 볼 때 같은 선 · 같은 범례.
 */
export function ResultCurve({ resultId }: { resultId: string }) {
  const [axes, setAxes] = useState<{ x: string; y: string } | null>(null)
  const curve = useResource(
    () => processingApi.curve(resultId, axes ?? undefined),
    [resultId, axes?.x, axes?.y]
  )
  const data = curve.data

  // 축과 점을 **같은 단위로** 맞춘다. 하나만 바꾸면 1000배 어긋난 그림이 된다.
  const points = useMemo<[number, number][]>(
    () =>
      (data?.points ?? []).map(([x, y]) => [
        toDisplay(x, data?.units[data.x]),
        toDisplay(y, data?.units[data.y]),
      ]),
    [data]
  )

  // 뒤에 깔 것 — 앞쪽 곡선과 보조선. 점과 **같은 단위로** 옮긴다.
  const extras = useMemo(() => {
    if (!data) return { background: [], marker: undefined }
    const unitX = data.units[data.x]
    const unitY = data.units[data.y]
    const shown = (line: [number, number][]): [number, number][] =>
      line.map(([x, y]) => [toDisplay(x, unitX), toDisplay(y, unitY)])
    const background: ChartLine[] = []
    if (data.context) {
      background.push({
        label: data.context.recomputed
          ? `자르기 전 공칭 곡선 (다시 계산한 참고 · ${data.context.stage_label} 뒤)`
          : `자르기 전 공칭 곡선 (${data.context.stage_label} 뒤)`,
        points: shown(data.context.points),
        ...GUIDE_TONES.context,
        dashed: data.context.recomputed,
      })
    }
    for (const guide of data.guides ?? []) {
      background.push({
        label:
          guide.kind === 'elastic'
            ? `탄성 직선 E ${formatScalar(guide.modulus, 'Pa')}`
            : `오프셋 ${formatScalar(guide.offset ?? 0, '1', 'strain')} 선`,
        points: shown(guide.points),
        ...GUIDE_TONES[guide.kind],
        dashed: true,
      })
    }
    const marker = data.yield_point
      ? {
          x: toDisplay(data.yield_point[0], unitX),
          label: `항복강도 ${formatScalar(data.yield_point[1], 'Pa')}`,
        }
      : undefined
    return { background, marker }
  }, [data])

  if (curve.error) return <ErrorNotice error={curve.error} />
  if (!data) return <p className="text-muted-foreground text-xs">곡선을 읽는 중…</p>

  const hasTrue = data.columns.includes('stress_true')

  return (
    <div>
      <div className="mb-2 flex flex-wrap items-center gap-2">
        {(['x', 'y'] as const).map((axis) => (
          <div key={axis} className="flex items-center gap-1">
            <span className="text-muted-foreground text-xs">{axis}</span>
            <Select
              value={data[axis]}
              onValueChange={(value) => setAxes({ ...{ x: data.x, y: data.y }, [axis]: value })}
            >
              <SelectTrigger className="h-8 w-52" aria-label={`${axis}축`}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {data.columns.map((column) => (
                  <SelectItem key={column} value={column}>
                    {column}
                    {data.units[column] && data.units[column] !== '1'
                      ? ` (${data.units[column]})`
                      : ''}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        ))}
        <span className="text-muted-foreground ml-auto text-xs">
          {data.row_count.toLocaleString('ko-KR')}행
        </span>
      </div>

      <CurveChart
        points={points}
        xLabel={axisLabel(data.x, data.units[data.x])}
        yLabel={axisLabel(data.y, data.units[data.y])}
        // **2열로 가면서 세로가 남았다.** 곡선이 오른쪽 한 칸을 통째로 쓰는데
        // 280 은 왼쪽 목록보다 훨씬 짧아, 채택 직전에 봐야 할 모양이 작게 눌린다.
        height={420}
        background={extras.background.length > 0 ? extras.background : undefined}
        marker={extras.marker}
      />

      {/* **선마다 무엇인지 적는다.** 색만 다르면 어느 선이 E 인지 사람이 추론해야 한다. */}
      {(extras.background.length > 0 || extras.marker) && (
        <ul
          aria-label="곡선 범례"
          className="text-muted-foreground mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs"
        >
          <li className="flex items-center gap-1.5">
            <span className="bg-primary inline-block h-0.5 w-4" />이 결과의 곡선
          </li>
          {extras.background.map((line) => (
            <li key={line.label} className="flex items-center gap-1.5">
              <span
                className={`inline-block w-4 border-t-2 ${line.dashed ? 'border-dashed' : ''} ${line.legend}`}
              />
              {line.label}
            </li>
          ))}
          {extras.marker && (
            <li className="flex items-center gap-1.5">
              <span className="inline-block h-3 w-px bg-current" />
              {extras.marker.label}
            </li>
          )}
        </ul>
      )}

      {data.context?.recomputed && (
        // **다시 계산한 그림이라는 것을 말한다.** 결과는 다시 계산하지 않는다는 것이 원칙이라
        // (ADR 0007), 이 점선은 저장된 값이 아니다.
        <p className="text-muted-foreground mt-2 text-xs">
          앞쪽 점선은 이 결과의 단계를 지금 원본에 다시 돌린 <b>참고 곡선</b>입니다 — 이 결과를
          저장할 때는 자르기 전 곡선을 함께 남기지 않았습니다. 다시 처리하면 저장된 곡선으로
          그립니다.
        </p>
      )}
      {data.context?.note && (
        <p className="mt-1 text-xs text-amber-700 dark:text-amber-400">{data.context.note}</p>
      )}
      {data.context_note && (
        <p className="mt-2 text-xs text-amber-700 dark:text-amber-400">{data.context_note}</p>
      )}

      {!hasTrue && (
        // **없는 것을 없다고 말한다.** 축 목록에 진응력이 안 보이는 이유를
        // 사람이 추론해야 하면 알려 준 것이 아니다.
        <p className="text-muted-foreground mt-2 text-xs">
          진응력·진소성변형률 축이 없습니다 — 이 결과를 만든 레시피에{' '}
          <b>진응력·진소성변형률</b> 단계가 없기 때문입니다. 그 단계를 넣고 다시
          처리하면 축 목록에 나타나고, CAE 카드도 그 열에서 만듭니다.
        </p>
      )}
    </div>
  )
}

/** 뒤에 까는 선 하나 — 그리는 색(`tone`)과 범례의 색(`legend`)을 함께 든다. */
type ChartLine = {
  points: [number, number][]
  label: string
  tone: string
  legend: string
  dashed?: boolean
}

/** 뒤에 까는 선의 색 — 이 결과의 곡선(primary)과 겹쳐도 갈린다. 범례는 같은 색을 테두리로
 *  쓴다(Tailwind 가 찾도록 클래스를 통째로 적는다). */
const GUIDE_TONES = {
  context: { tone: 'stroke-zinc-500 dark:stroke-zinc-300', legend: 'border-zinc-500 dark:border-zinc-300' },
  elastic: {
    tone: 'stroke-amber-600 dark:stroke-amber-400',
    legend: 'border-amber-600 dark:border-amber-400',
  },
  offset: {
    tone: 'stroke-rose-600 dark:stroke-rose-400',
    legend: 'border-rose-600 dark:border-rose-400',
  },
} as const
