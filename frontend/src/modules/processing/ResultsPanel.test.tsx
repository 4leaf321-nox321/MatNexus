/**
 * 처리 결과 — **채택 직전에 곡선과 숫자를 함께 본다.**
 *
 * 채택은 「이 곡선을 이 시험의 물성으로 삼는다」 는 결정이다. 그러니 그 자리에서
 * 하는 질문은 하나다 — **「이 곡선에서 이 값이 나오는 게 맞나」.** 곡선과 스칼라가
 * 세로로 쌓여 있으면 곡선을 보고 스크롤을 내려 숫자를 보고 다시 올라와야 하고,
 * 그 왕복 중에 둘을 나란히 견주지 못한다.
 *
 * 그래서 무는 자리를 「두 열이다」(그건 화면에서 눈으로 본다) 가 아니라
 * **「펼치면 둘이 함께 뜬다」** 에 둔다 — 배치를 고치다 한쪽을 떨어뜨리는 것이
 * 실제로 일어나는 사고이고(이 배치 작업이 곡선을 다른 자리로 옮겼다), jsdom 이
 * 잡을 수 있는 것도 그것이다.
 */

import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ResultsPanel } from '@/modules/processing/ResultsPanel'

const results = vi.fn()
const curve = vi.fn()
const removeResult = vi.fn()

vi.mock('@/modules/processing/api', async () => {
  const actual =
    await vi.importActual<typeof import('@/modules/processing/api')>('@/modules/processing/api')
  return {
    ...actual,
    processingApi: {
      results: (...args: unknown[]) => results(...args),
      curve: (...args: unknown[]) => curve(...args),
      adopt: vi.fn(),
      unadopt: vi.fn(),
      removeResult: (...args: unknown[]) => removeResult(...args),
    },
  }
})

const RESULT = {
  id: 'r1',
  created_at: '2026-08-30T01:00:00Z',
  created_by: '홍길동',
  is_adopted: false,
  recipe_key: null,
  recipe_label: null,
  scalars: [
    {
      key: 'tensile_strength',
      label: '인장강도',
      value: 3.1e8,
      si_unit: 'Pa',
      dimension: 'stress',
    },
  ],
  stages: [{ plugin: 'tensile.strength', label: '인장강도', version: 1, notes: [] }],
  steps: [{ plugin: 'tensile.strength', options: {} }],
  row_count: 2,
  columns: ['strain', 'stress'],
}

beforeEach(() => {
  vi.clearAllMocks()
  results.mockResolvedValue([RESULT])
  curve.mockResolvedValue({
    points: [
      [0, 0],
      [0.01, 3.1e8],
    ],
    returned: 2,
    row_count: 2,
    columns: ['strain', 'stress'],
    units: { strain: '1', stress: 'Pa' },
    x: 'strain',
    y: 'stress',
  })
})

describe('진응력이 없을 때', () => {
  it('하나도 없으면 채택하기 전에 말한다', async () => {
    // 실측(2026-09-11): 채택된 시험 52건 중 33건이 진응력 없이 채택돼 있었다.
    // 그 사실은 세 화면 건너 카드 탭에서야 드러나고, 그때는 다시 처리하는 것
    // 말고 방법이 없다(결과는 불변이다).
    results.mockResolvedValue([RESULT])
    render(<ResultsPanel testRunId="t1" />)
    expect(
      await screen.findByText(/진응력 열을 가진 결과가 하나도 없습니다/)
    ).toBeInTheDocument()
  })

  it('있으면 그 말을 안 한다', async () => {
    // 늘 뜨는 경고는 아무도 안 읽는다.
    results.mockResolvedValue([{ ...RESULT, columns: ['strain', 'stress', 'stress_true'] }])
    render(<ResultsPanel testRunId="t1" />)
    await screen.findByRole('button', { name: /채택/ })
    expect(screen.queryByText(/진응력 열을 가진 결과가 하나도 없습니다/)).toBeNull()
  })
})

describe('레시피 판', () => {
  it('레시피 그대로 돌린 결과는 몇 번째 판인지 함께 적는다', async () => {
    // VOC 45(2026-11-14) — 같은 레시피로 돌린 결과끼리 견줄 때 중간에 레시피가 바뀌었는지
    // 알 수 없었다. 옛 결과(판 모름)는 이름만.
    results.mockResolvedValue([
      { ...RESULT, recipe_key: 'tensile_std', recipe_label: '표준 인장', recipe_revision: 2 },
    ])
    render(<ResultsPanel testRunId="t1" />)
    expect(await screen.findByText('표준 인장 · 2판')).toBeInTheDocument()
  })
})

describe('시도 지우기', () => {
  // 지울 길이 없어서 잘못 돌린 것까지 영원히 남았다(2026-09-11 지적).
  it('확인을 거쳐 지운다', async () => {
    const user = userEvent.setup()
    removeResult.mockResolvedValue(undefined)
    render(<ResultsPanel testRunId="t1" />)

    await user.click(await screen.findByRole('button', { name: '이 결과 삭제' }))
    // **무엇이 사라지는지 적는다.** 결과는 되살릴 데가 없다.
    expect(
      await screen.findByRole('heading', { name: '이 처리 결과를 지울까요?' })
    ).toBeInTheDocument()
    expect(screen.getByText(/휴지통이 없습니다/)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '삭제' }))
    await waitFor(() => expect(removeResult).toHaveBeenCalledWith('r1'))
  })

  it('채택된 것에는 단추가 없다', async () => {
    // 서버도 막지만, 누를 수 있게 두면 눌러 보고 거절당한 뒤에야 규칙을 안다.
    results.mockResolvedValue([{ ...RESULT, is_adopted: true }])
    render(<ResultsPanel testRunId="t1" />)

    expect(await screen.findByRole('button', { name: '채택 거두기' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '이 결과 삭제' })).toBeNull()
  })

  it('막히면 그 이유가 보인다', async () => {
    // 반복 시편 통계가 근거로 싣고 있으면 서버가 409 로 막는다 — 그 말이
    // 화면에 안 뜨면 사람은 단추가 고장 난 줄 안다.
    const user = userEvent.setup()
    removeResult.mockRejectedValue(new Error('반복 시편 통계 2건이 이 결과를 근거로 싣고 있어'))
    render(<ResultsPanel testRunId="t1" />)

    await user.click(await screen.findByRole('button', { name: '이 결과 삭제' }))
    await user.click(screen.getByRole('button', { name: '삭제' }))
    expect(await screen.findByText(/반복 시편 통계 2건/)).toBeInTheDocument()
  })
})

describe('결과 펼치기', () => {
  it('곡선과 요약값이 함께 뜬다', async () => {
    // **둘 중 하나만 뜨면 채택을 눈감고 누르게 된다.**
    const user = userEvent.setup()
    render(<ResultsPanel testRunId="run-1" />)

    await user.click(await screen.findByRole('button', { name: '펼치기' }))
    await waitFor(() => expect(curve).toHaveBeenCalledWith('r1', undefined))
    // 스칼라 칸과 단계 목록 둘 다 이 이름을 쓴다 — 하나만 세지 않는다.
    expect(screen.getAllByText('인장강도').length).toBeGreaterThan(0)
  })

  // 2026-10-03 운영 지적: 진응력 단계가 항복 앞을 버려, 채택 화면 곡선이 항복점에서 시작했다.
  const CUT = {
    points: [
      [0.004, 3.0e8],
      [0.05, 3.6e8],
    ],
    returned: 2,
    row_count: 2,
    columns: ['strain_engineering', 'stress_engineering', 'stress_true'],
    units: { strain_engineering: '1', stress_engineering: 'Pa', stress_true: 'Pa' },
    x: 'strain_engineering',
    y: 'stress_engineering',
    context: {
      points: [
        [0, 0],
        [0.0015, 3.0e8],
        [0.05, 3.6e8],
      ],
      stage_label: '5. 항복강도',
      recomputed: false,
      note: null,
    },
    context_note: null,
    guides: [
      {
        kind: 'elastic',
        modulus: 2.0e11,
        offset: null,
        points: [
          [0, 0],
          [0.0018, 3.6e8],
        ],
      },
      {
        kind: 'offset',
        modulus: 2.0e11,
        offset: 0.002,
        points: [
          [0.002, 0],
          [0.0038, 3.6e8],
        ],
      },
    ],
    yield_point: [0.0035, 3.0e8],
  }

  it('공칭 축이면 자르기 전 곡선 · E 선 · 오프셋 선 · 항복점이 범례와 함께 선다', async () => {
    curve.mockResolvedValue(CUT)
    const user = userEvent.setup()
    render(<ResultsPanel testRunId="run-1" />)
    await user.click(await screen.findByRole('button', { name: '펼치기' }))

    // 데이터로 그려진 것을 기다린다 — 범례는 서버가 앞쪽 곡선을 줬을 때만 선다.
    const legend = within(await screen.findByRole('list', { name: '곡선 범례' }))
    expect(legend.getByText('자르기 전 공칭 곡선 (5. 항복강도 뒤)')).toBeInTheDocument()
    expect(legend.getByText(/^탄성 직선 E 200 GPa/)).toBeInTheDocument()
    expect(legend.getByText(/^오프셋 .* 선$/)).toBeInTheDocument()
    expect(legend.getByText(/^항복강도 300/)).toBeInTheDocument()
    // 저장된 곡선이면 「참고」 라고 하지 않는다.
    expect(screen.queryByText(/참고 곡선/)).toBeNull()
  })

  it('다시 계산한 참고 곡선이면 그렇다고 적고, 어긋나면 그 말도 선다', async () => {
    curve.mockResolvedValue({
      ...CUT,
      context: { ...CUT.context, recomputed: true, note: '첫 점과 3.0% 어긋납니다' },
    })
    const user = userEvent.setup()
    render(<ResultsPanel testRunId="run-1" />)
    await user.click(await screen.findByRole('button', { name: '펼치기' }))

    const legend = within(await screen.findByRole('list', { name: '곡선 범례' }))
    expect(
      legend.getByText('자르기 전 공칭 곡선 (다시 계산한 참고 · 5. 항복강도 뒤)')
    ).toBeInTheDocument()
    expect(screen.getByText(/참고 곡선/)).toBeInTheDocument()
    expect(screen.getByText('첫 점과 3.0% 어긋납니다')).toBeInTheDocument()
  })

  it('앞쪽 곡선을 못 그렸으면 그 이유가 선다', async () => {
    curve.mockResolvedValue({
      ...CUT,
      context: null,
      context_note: '앞쪽 곡선을 다시 그리지 못했습니다 — 원본 곡선이 없습니다.',
    })
    const user = userEvent.setup()
    render(<ResultsPanel testRunId="run-1" />)
    await user.click(await screen.findByRole('button', { name: '펼치기' }))

    expect(await screen.findByText(/다시 그리지 못했습니다/)).toBeInTheDocument()
    // 보조선은 저장된 값이라 그대로 선다.
    const legend = within(screen.getByRole('list', { name: '곡선 범례' }))
    expect(legend.getByText(/^탄성 직선 E/)).toBeInTheDocument()
  })
})

describe('경고가 있는 결과', () => {
  // 2026-11-14(VOC 53~58): 경고가 화면에만 뜨고 채택 · 카드에서 사라졌다. 서버도 확인 없이는
  // 409 로 막는다 — 여기서는 그 확인을 사람이 읽을 수 있는 대화로 받는지 본다.
  it('채택하기 전에 경고를 보이고, 확인하면 확인과 함께 채택한다', async () => {
    const { processingApi } = await import('@/modules/processing/api')
    results.mockResolvedValue([
      {
        ...RESULT,
        warnings: [
          {
            source: 'test',
            label: '시험 점검',
            message: '파일의 시험 속도 5 mm/min 가 입력한 10 mm/min 와 다릅니다',
          },
        ],
      },
    ])
    const user = userEvent.setup()
    render(<ResultsPanel testRunId="run-1" />)
    expect(await screen.findByText('경고 1')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /채택/ }))
    const dialog = within(await screen.findByRole('dialog'))
    expect(dialog.getByText(/시험 속도 5 mm\/min/)).toBeInTheDocument()
    expect(processingApi.adopt).not.toHaveBeenCalled()

    await user.click(dialog.getByRole('button', { name: '확인하고 채택' }))
    await waitFor(() => expect(processingApi.adopt).toHaveBeenCalledWith('r1', true))
  })

  it('경고가 없으면 묻지 않고 채택한다', async () => {
    const { processingApi } = await import('@/modules/processing/api')
    const user = userEvent.setup()
    render(<ResultsPanel testRunId="run-1" />)
    await user.click(await screen.findByRole('button', { name: /채택/ }))
    await waitFor(() => expect(processingApi.adopt).toHaveBeenCalledWith('r1', false))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
})

describe('낡은 결과 (2026-11-15)', () => {
  // 옛 시편 치수 · 옛 원본으로 낸 결과 — 서버가 까닭을 「낡은 결과」 경고 줄로 싣고, 채택은 같은
  // 확인을 받는다. 전에는 표지가 원본 교체만 말했다(치수를 고친 뒤의 결과도 「옛 원본」 으로 읽혔다).
  it('「낡은 결과」 표지에 까닭이 서고, 채택은 확인을 거친다', async () => {
    const { processingApi } = await import('@/modules/processing/api')
    const why = '처리할 때 쓴 시편 치수가 지금 값과 다릅니다 — 시편 초기 단면적 12.5 mm2 → 15 mm2(+20.00 %).'
    results.mockResolvedValue([
      { ...RESULT, stale: true, warnings: [{ source: 'test', label: '낡은 결과', message: why }] },
    ])
    const user = userEvent.setup()
    render(<ResultsPanel testRunId="run-1" />)
    const badge = await screen.findByText('낡은 결과')
    expect(badge).toHaveAttribute('title', why)

    await user.click(screen.getByRole('button', { name: /채택/ }))
    const dialog = within(await screen.findByRole('dialog'))
    expect(dialog.getByText(/시편 초기 단면적/)).toBeInTheDocument()
    expect(processingApi.adopt).not.toHaveBeenCalled()
    await user.click(dialog.getByRole('button', { name: '확인하고 채택' }))
    await waitFor(() => expect(processingApi.adopt).toHaveBeenCalledWith('r1', true))
  })
})

describe('고칠 수 없는 시험', () => {
  it('채택 단추를 끄고 까닭을 말풍선으로 단다', async () => {
    // 2026-11-28 전반 점검: 서버는 막는데 단추가 서 있어, 눌러 보고 403 을 받은 뒤에야 알았다.
    render(
      <ResultsPanel
        testRunId="t1"
        access={{
          can_edit: false,
          can_hand_over: false,
          edit_workspace: null,
          edit_workspace_slug: null,
          reason: '등록자 · 편집을 받은 부서만 고칩니다',
          registrant: '홍길동',
          registrant_id: 'u1',
        }}
      />
    )
    const adopt = await screen.findByRole('button', { name: /채택/ })
    expect(adopt).toBeDisabled()
    expect(adopt).toHaveAttribute('title', '등록자 · 편집을 받은 부서만 고칩니다')
  })
})
