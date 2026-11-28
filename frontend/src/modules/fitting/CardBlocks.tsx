/**
 * 물성 카드의 내용 — **선언만으로 그린다.**
 *
 * 전에는 이 화면이 `elastic.youngs_modulus`·`hardening.relative_rmse` 를 이름으로
 * 알고 있었다. 점탄성을 더하려면 여기에도 갈래를 하나 더 넣어야 했고, 초탄성이면
 * 또 하나였다 — 폴리머 점탄성에서 D7 이 못 미친 45%(저장·API·화면) 중 화면 몫이
 * 정확히 이것이다.
 *
 * 지금은 `GET /fitting/blocks` 가 준 선언으로 그린다. **이 파일은 물성의 이름을
 * 하나도 모른다.** 새 물성이 붙어도 여기는 안 고친다.
 *
 * ## 표는 접는다
 *
 * 소성 표 하나가 수천 점이다. 다 그리면 카드 목록이 못 쓰게 된다. 대신 **몇 행을
 * 감췄는지 말한다** — 조용히 자르면 그것이 전부인 줄 안다.
 */

import { useState } from 'react'

import { CardRemarks } from '@/modules/fitting/CardRemarks'
import type { Remark } from '@/modules/fitting/CardRemarks'
import type { BlockSpec, Produced, PropertyCard } from '@/modules/fitting/api'
import { plotLine } from '@/modules/fitting/plotLine'
import { CurveChart } from '@/modules/tests/CurveChart'
import { Badge } from '@/shared/components/ui/badge'
import { WarningList, type WarningItem } from '@/shared/components/WarningList'
import { axisLabel, formatScalar, toDisplay } from '@/shared/units'

/** 표를 이만큼만 편다. 나머지는 몇 행인지 말한다. */
const ROW_LIMIT = 6

/**
 * 값이 어디서 왔는가. **7850 이 실측인지 관례값인지 화면만 봐서는 모른다.**
 *
 * 규약은 `<키>_source` 다(`matcore.cards` 참조) — 새 블록이 저절로 따라온다.
 */
const SOURCE_LABELS: Record<string, string> = {
  measured: '실측',
  sample: '시료 실측',
  material: '재료 공칭',
  manual: '직접 입력',
  mixed: '실측 · 입력 섞임',
  prony: 'Prony 적합',
  statistics: '시험 평균',
  lve: '선형 점탄성 구간',
}

/**
 * 사람이 적은 값의 출처(ADR 0016). `declared:<어디서>` 로 온다.
 *
 * **「적은 값」이라는 사실이 앞에 온다.** 선팽창계수(CTE) 옆의 `(문헌)` 은 그 값이
 * 이 시험들에서 나오지 않았다는 뜻이고, 그것이 핸드북 이름보다 먼저 알아야 할
 * 것이다.
 */
const DECLARED_LABELS: Record<string, string> = {
  literature: '문헌',
  standard: '규격',
  datasheet: '제품 시트',
  millsheet: '밀시트',
  estimate: '추정',
}

/**
 * 자료 관리자가 승인한 선언 값의 꼬리 — `declared:literature+approved`(ADR 0049). 서버
 * `tiers.APPROVED_MARK` 와 같은 낱말이다. 카드는 만들 때의 승인을 칸에 든다.
 */
const APPROVED_MARK = '+approved'

/**
 * 문헌 카탈로그에서 받아 온 선언 값의 그 문헌 등급 — `declared:literature+catalog1`(2026-10-03).
 * 서버 `tiers.CATALOG_MARK` 와 같은 낱말이고, 승인 꼬리는 그 뒤에 붙는다.
 */
const CATALOG_MARK = /\+catalog([1-4])$/

function originOf(source: string): string {
  if (source.startsWith('declared:')) {
    let token = source.slice('declared:'.length)
    const approved = token.endsWith(APPROVED_MARK)
    if (approved) token = token.slice(0, -APPROVED_MARK.length)
    const fetched = CATALOG_MARK.exec(token)
    if (fetched) token = token.slice(0, fetched.index)
    return [
      '적은 값',
      DECLARED_LABELS[token],
      fetched ? `문헌 ${fetched[1]}등급` : null,
      approved ? '승인' : null,
    ]
      .filter(Boolean)
      .join(' · ')
  }
  // **묶음이 낸 값 · 등가값**(2026-11-14, VOC 49). 등가값은 그 칸이 뜻하는 시험이 아니라는 표지다
  // — 굽힘 등가 E 를 탄성 E 칸에 둘 때(등급 3 상한).
  if (source.startsWith('equivalent:')) return `${source.slice('equivalent:'.length)} 등가`
  if (source.startsWith('group:')) return '묶음'
  return SOURCE_LABELS[source] ?? ''
}

function cell(value: unknown, siUnit: string | null | undefined, span = false): string {
  if (value === null || value === undefined) return '—'
  // 폭(`is_span`)은 오프셋을 빼지 않는다 — WLF C2 51.6 K 가 -221.6 °C 로 섰다(2026-11-15).
  if (typeof value === 'number') return formatScalar(value, siUnit, undefined, span)
  if (typeof value === 'boolean') return value ? '예' : '아니오'
  return String(value)
}

function Values({ spec, values }: { spec: BlockSpec; values: Record<string, unknown> }) {
  const shown = spec.produces.filter((one) => values[one.key] !== undefined)
  if (shown.length === 0) return null
  return (
    <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm sm:grid-cols-4">
      {shown.map((one) => {
        const origin = originOf(String(values[`${one.key}_source`] ?? ''))
        // **근거 문서를 값에 붙인다.** 「문헌」만으로는 어느 핸드북 몇 판인지
        // 알 수 없고, 값이 의심스러울 때 확인할 길이 없다.
        const reference = values[`${one.key}_reference`]
        return (
          <div key={one.key}>
            <dt className="text-muted-foreground text-xs" title={one.help ?? undefined}>
              {one.label}
            </dt>
            <dd className="tabular-nums">
              {cell(values[one.key], one.si_unit, one.is_span ?? false)}
              {/* **값과 함께 출처를 보인다.** 나중에 "이 물성 어디서 났나" 를
                  묻는 자리에서 그 오해가 제일 비싸다. */}
              {origin && (
                <span
                  className="text-muted-foreground ml-1 text-xs"
                  title={typeof reference === 'string' ? reference : undefined}
                >
                  ({origin})
                </span>
              )}
            </dd>
          </div>
        )
      })}
    </dl>
  )
}

function Rows({ columns: declared, rows }: { columns: Produced[]; rows: Record<string, unknown>[] }) {
  if (rows.length === 0) return null
  const shown = rows.slice(0, ROW_LIMIT)
  // **어느 행에도 없는 열은 세우지 않는다** — 시편 하나로 만든 온도별 카드에 「E′ 변동계수」
  // 칸이 줄마다 비어 서면 값이 빠진 것처럼 읽힌다.
  const columns = declared.filter((one) => rows.some((row) => row[one.key] != null))
  return (
    <div className="mt-2 overflow-x-auto">
      <table className="text-xs">
        <thead>
          <tr className="text-muted-foreground">
            {columns.map((one) => (
              <th key={one.key} className="pr-4 pb-0.5 text-left font-normal">
                {one.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {shown.map((row, index) => (
            <tr key={index} className="border-t">
              {columns.map((one) => (
                <td key={one.key} className="py-0.5 pr-4 tabular-nums">
                  {/* **행이 자기 단위를 들면 그것이 이긴다** — 경화식 파라미터는
                      식마다 단위가 다르다. */}
                  {cell(row[one.key], (row.si_unit as string | undefined) ?? one.si_unit)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > shown.length && (
        <p className="text-muted-foreground mt-1 text-xs">
          …그 아래 {rows.length - shown.length}행은 접었습니다. 내보내면 전부 나갑니다.
        </p>
      )}
    </div>
  )
}

/**
 * 블록의 **그래프**(2026-10-22) — 선언(`spec.plot`)대로 점과 계수 선을 그린다. 블록 이름은 모른다.
 *
 * v1.285.0 보고: S-N 카드를 만들었는데 피팅 계수로 수명선도를 볼 수 없었다. 이미 만든 카드도
 * 점(`rows`)과 계수(`values`)만으로 그린다 — 서버에 다시 묻지 않는다. 선은 점이 있는 범위만
 * 그린다(외삽하지 않는다). 펴 둔 표가 그렇듯 그래프도 눌러야 펴진다 — 카드가 화면을 덜 먹게.
 *
 * 묶음 결과(재료 화면의 글로벌 피팅)도 이것으로 그린다 — 점이 같은 키를 들고 있으면 같은 그림이다.
 */
export function BlockPlotView({
  spec,
  values,
  rows,
}: {
  spec: BlockSpec
  values: Record<string, unknown>
  rows: Record<string, unknown>[]
}) {
  const [open, setOpen] = useState(false)
  const plot = spec.plot
  if (!plot) return null
  const xColumn = spec.rows.find((one) => one.key === plot.x)
  const yColumn = spec.rows.find((one) => one.key === plot.y)
  const hollowColumn = plot.hollow ? spec.rows.find((one) => one.key === plot.hollow) : undefined
  const points = rows
    .map((row) => ({
      x: Number(row[plot.x]),
      y: Number(row[plot.y]),
      hollow: plot.hollow ? Number(row[plot.hollow]) === 1 : false,
    }))
    .filter((one) => Number.isFinite(one.x) && Number.isFinite(one.y))
  if (points.length === 0) return null

  const shown = (x: number, y: number): [number, number] => [
    toDisplay(x, xColumn?.si_unit),
    toDisplay(y, yColumn?.si_unit),
  ]
  const solid = points.filter((one) => !one.hollow).map((one) => shown(one.x, one.y))
  const hollow = points.filter((one) => one.hollow).map((one) => shown(one.x, one.y))

  // 계수 선 — 점(빈 점을 빼고, 없으면 전부)이 있는 x 범위에서만. 꺾이는 선(2구간 S-N)도
  // 같은 길이다(`plotLine`).
  const span = (points.some((one) => !one.hollow) ? points.filter((one) => !one.hollow) : points)
    .map((one) => one.x)
    .filter((x) => !plot.log_x || x > 0)
  const line =
    span.length > 0
      ? plotLine(plot, values, Math.min(...span), Math.max(...span)).map(([x, y]) => shown(x, y))
      : []

  return (
    <div className="my-2">
      <button
        type="button"
        className="text-primary text-xs underline-offset-2 hover:underline"
        aria-expanded={open}
        onClick={() => setOpen((current) => !current)}
      >
        {open ? '그래프 접기' : '그래프 보기'}
      </button>
      {open && (
        <div className="mt-1">
          <CurveChart
            points={line}
            pointsLabel="계수로 그린 선"
            dots={[
              { points: solid, label: '점' },
              ...(hollow.length > 0
                ? [{ points: hollow, label: hollowColumn?.label ?? '빈 점', hollow: true }]
                : []),
            ]}
            xLabel={axisLabel(xColumn?.label ?? plot.x, xColumn?.si_unit)}
            yLabel={axisLabel(yColumn?.label ?? plot.y, yColumn?.si_unit)}
            logX={plot.log_x}
            logY={plot.log_y}
            height={300}
          />
        </div>
      )}
    </div>
  )
}

export function CardBlocks({
  specs,
  card,
  canRemoveRemark,
  onRemoveRemark,
}: {
  specs: BlockSpec[]
  card: PropertyCard
  /** 사람이 남긴 코멘트를 지울 수 있나 — 주면 그 줄에 지우기 단추가 선다(판정은 서버). */
  canRemoveRemark?: (remark: Remark) => boolean
  onRemoveRemark?: (remark: Remark) => void
}) {
  const blocks = (card.blocks ?? {}) as Record<string, Record<string, unknown>>
  const present = specs.filter((spec) => blocks[spec.key])

  return (
    <div className="mt-2 space-y-3">
      {/* **없던 일로 하지 않는다.** 이 카드를 만든 계산이 지금 코드에 없다. */}
      {card.problem && (
        <p className="text-amber-700 text-xs dark:text-amber-500">{card.problem}</p>
      )}
      {/* 근거 시험이 다른 두께의 재료로 옮겨진 일 따위 — 값은 그대로라 말로 남는다. */}
      <CardRemarks card={card} canRemove={canRemoveRemark} onRemove={onRemoveRemark} />
      {/* **근거 시험들의 경고**(2026-11-14, VOC 53~58) — 채택할 때 확인한 처리 경고와 시편마다
          다른 속도. 막지 않고 카드에 남긴다. */}
      <WarningList
        title="근거 시험의 경고"
        className="text-xs"
        items={((card.source as { warnings?: WarningItem[] } | null)?.warnings ?? []) as WarningItem[]}
      />
      {/* **카드 근거 메모**(2026-11-14 검토) — 평균에서 뺀 온도 · 한 시편뿐인 줄 · 로트 섞임 ·
          값이 어디서 왔는지. 저장만 되고 그리는 화면이 없어 사람은 못 봤다(AI 는 봤다). */}
      <SourceNotes card={card} />

      {present.map((spec) => {
        const payload = blocks[spec.key]
        const values = (payload.values ?? {}) as Record<string, unknown>
        const rows = (payload.rows ?? []) as Record<string, unknown>[]
        const notes = (payload.notes ?? []) as string[]
        return (
          <section key={spec.key}>
            <div className="mb-1 flex items-center gap-1.5">
              <h4 className="text-sm font-medium" title={spec.help}>
                {spec.label}
              </h4>
              {/* **실리지 않는다고 쓸모없는 것이 아니라 실리는 자리가 다르다** —
                  경화식은 표로 나가고 식은 덱 주석에 남는다. */}
              {!spec.in_deck && (
                <Badge variant="outline" className="text-xs">
                  덱에 안 실림
                </Badge>
              )}
            </div>
            <Values spec={spec} values={values} />
            {spec.plot && <BlockPlotView spec={spec} values={values} rows={rows} />}
            <Rows columns={spec.rows} rows={rows} />
            {notes.map((note, index) => (
              <p key={index} className="text-muted-foreground mt-1 text-xs">
                {note}
              </p>
            ))}
          </section>
        )
      })}
    </div>
  )
}

/** 카드의 근거 메모(`source.notes`) — 문장 그대로, 차례대로. 없으면 아무것도 안 그린다. */
function SourceNotes({ card }: { card: PropertyCard }) {
  const raw = (card.source as { notes?: unknown } | null)?.notes
  // 블록이 제 메모로 이미 보이는 문장은 두 번 적지 않는다(묶음 경고가 양쪽에 실린다).
  const shown = new Set(
    Object.values((card.blocks ?? {}) as Record<string, { notes?: unknown }>).flatMap((block) =>
      Array.isArray(block?.notes) ? block.notes.map(String) : []
    )
  )
  const notes = Array.isArray(raw)
    ? [...new Set(raw.map(String))].filter((one) => one.trim() !== '' && !shown.has(one))
    : []
  if (notes.length === 0) return null
  return (
    <section aria-label="카드 근거">
      <h4 className="mb-1 text-sm font-medium">카드 근거</h4>
      <ul className="list-disc space-y-0.5 pl-5 text-xs">
        {notes.map((note, index) => (
          <li key={index}>{note}</li>
        ))}
      </ul>
    </section>
  )
}

/**
 * 카드 한 장의 **요약 칩** — 접힌 카드가 무엇을 들고 있는지 한 줄로.
 *
 * 카드마다 블록 값을 전부 펼치면 한 장이 화면 절반을 먹는다(2026-09-05 실사용:
 * 「한 카드가 차지하는 공간이 너무 넓다」). 블록마다 이름과 **첫 숫자 값 하나**만
 * 적고, 표는 행 수만 적는다. 펼치면 `CardBlocks` 가 전부 보인다.
 */
export function BlockChips({ specs, card }: { specs: BlockSpec[]; card: PropertyCard }) {
  const blocks = card.blocks as Record<string, { values?: Record<string, unknown>; rows?: unknown[] }>
  const present = specs.filter((spec) => blocks[spec.key])
  if (present.length === 0) return null
  return (
    <span className="flex flex-wrap gap-1">
      {present.map((spec) => {
        const payload = blocks[spec.key]
        const values = payload.values ?? {}
        const first = spec.produces.find((one) => typeof values[one.key] === 'number')
        const rows = payload.rows?.length ?? 0
        const said = first
          ? `${first.label} ${formatScalar(values[first.key] as number, first.si_unit)}`
          : rows > 0
            ? `${rows}행`
            : ''
        return (
          <Badge key={spec.key} variant="outline" className="font-normal">
            {spec.label}
            {said && <span className="text-muted-foreground ml-1">{said}</span>}
          </Badge>
        )
      })}
    </span>
  )
}
