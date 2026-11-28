/**
 * 시료·시편 탐색기 — **아코디언을 걷으면서 무엇이 사라졌나.**
 *
 * 표로 바꾸는 것은 배치 변경이지만, 그 과정에서 **편집·삭제·시편 추가가 함께
 * 사라지면 그건 개선이 아니라 기능 삭제다.** 아코디언 줄에 달려 있던 일들이라
 * 옮기다 빠뜨리기 쉽고, 화면을 열어 보기 전에는 티가 안 난다.
 *
 * 그래서 무는 자리를 「표가 뜬다」 가 아니라 셋에 둔다:
 *
 *   1. 시료를 안 눌러도 첫 시료의 시편이 보이는가 — 한 항목짜리 층을 눌러서
 *      통과하게 하지 않는 것이 표로 바꾼 이유다.
 *   2. **아코디언에 있던 일이 다 있는가** (시료 편집·밀시트·삭제 · 시편 추가·
 *      편집·삭제 · 표로 시험 넣기).
 *   3. 시료를 바꾸면 고른 시편이 풀리는가 — 안 풀면 오른쪽에 남의 시편의 시험이
 *      떠 있고, 그것이 어느 시편의 것인지 화면에 없다.
 */

import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { SampleExplorer } from '@/modules/materials/SampleExplorer'

const specimens = vi.fn()
const removeSpecimen = vi.fn()
const sampleDeletePlan = vi.fn()
const removeSampleCascade = vi.fn()
const specimenDeletePlan = vi.fn()
const removeSpecimens = vi.fn()

vi.mock('@/modules/materials/api', async () => {
  const actual = await vi.importActual<typeof import('@/modules/materials/api')>(
    '@/modules/materials/api'
  )
  return {
    ...actual,
    materialsApi: {
      ...actual.materialsApi,
      specimens: (...a: unknown[]) => specimens(...a),
      removeSpecimen: (...a: unknown[]) => removeSpecimen(...a),
      sampleDeletePlan: (...a: unknown[]) => sampleDeletePlan(...a),
      removeSampleCascade: (...a: unknown[]) => removeSampleCascade(...a),
      specimenDeletePlan: (...a: unknown[]) => specimenDeletePlan(...a),
      removeSpecimens: (...a: unknown[]) => removeSpecimens(...a),
    },
  }
})

vi.mock('@/modules/tests/SpecimenTests', () => ({
  SpecimenTests: ({ specimenName }: { specimenName: string }) => (
    <div>시험 목록: {specimenName}</div>
  ),
}))

const SAMPLES = [
  {
    id: 's1',
    record_name: 'SECC_1.0__01',
    lot_no: 'L24-0117',
    manufacturer: '포스코',
    specimen_count: 2,
    test_run_count: 1,
    adopted_count: 1,
    failed_count: 0,
  },
  {
    id: 's2',
    record_name: 'SECC_1.0__02',
    lot_no: 'L24-0218',
    manufacturer: '현대제철',
    specimen_count: 1,
    test_run_count: 0,
    adopted_count: 0,
    failed_count: 0,
  },
]

const specimen = (id: string, name: string, orientation: string, runs = 0, failed = 0) => ({
  id,
  record_name: name,
  orientation,
  standard: 'ASTM E8',
  sizes: [],
  test_run_count: runs,
  adopted_count: runs > failed ? 1 : 0,
  failed_count: failed,
  created_at: '2026-08-01T00:00:00Z',
  registered_by: null,
})

function show(focus: { sample?: string; specimen?: string } = {}) {
  render(
    <MemoryRouter>
      <SampleExplorer
        materialId="m1"
        samples={SAMPLES as never}
        onChanged={() => {}}
        onAddSample={() => {}}
        focusSampleId={focus.sample}
        focusSpecimenId={focus.specimen}
      />
    </MemoryRouter>
  )
}

/** jsdom 에는 `matchMedia` 가 없다. 폭을 흉내 낸다. */
function screenWidth(wide: boolean) {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: wide,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  }))
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  screenWidth(false)
  specimens.mockImplementation((sampleId: string) =>
    Promise.resolve(
      sampleId === 's1'
        ? [specimen('p1', 'MD_01', 'MD', 2), specimen('p2', 'TD_01', 'TD')]
        : [specimen('p3', 'DD_01', 'DD')]
    )
  )
})

describe('첫 화면', () => {
  it('시료를 안 눌러도 첫 시료의 시편이 보인다', async () => {
    // **한 항목짜리 층을 눌러서 통과하게 하지 않는다** — 아코디언에서 가장 자주
    // 하던 헛클릭이 그것이었다.
    show()
    expect(await screen.findByText('MD_01')).toBeInTheDocument()
    expect(screen.getByText('TD_01')).toBeInTheDocument()
  })

  it('시료를 가르는 것은 이름이 아니라 로트·제조사다', async () => {
    // `__01`·`__02` 만으로는 무엇이 다른지 알 수 없다.
    show()
    expect(await screen.findByText(/포스코 · L24-0117/)).toBeInTheDocument()
  })
})

describe('아코디언에 있던 일', () => {
  it('시료 편집 · 밀시트 · 삭제가 남아 있다', async () => {
    show()
    await screen.findByText('MD_01')
    // **줄마다 붙는다.** 이름에 그 시료가 들어가야 무엇을 고치는지 화면이 말한다.
    expect(
      screen.getByRole('button', { name: 'SECC_1.0__01 편집' })
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'SECC_1.0__01 삭제' })
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /밀시트/ })).toBeInTheDocument()
  })

  it('줄마다 제 것이 붙는다 — 시료가 둘이면 단추도 두 벌', async () => {
    // 머리에 하나만 두면 목록이 길 때 무엇에 거는지 안 보인다.
    show()
    await screen.findByText('MD_01')
    expect(screen.getByRole('button', { name: 'SECC_1.0__02 편집' })).toBeInTheDocument()
  })

  it('편집을 누르면 그 줄이 고른 것이 된다', async () => {
    // **누른 줄이 곧 대상이다.** 안 그러면 창에 뜬 이름과 목록에서 강조된 줄이
    // 어긋나고, 그때 사람은 남의 시료를 고치고 있다.
    const user = userEvent.setup()
    show()
    await screen.findByText('MD_01')
    await user.click(screen.getByRole('button', { name: 'SECC_1.0__02 편집' }))
    expect(await screen.findByText('DD_01')).toBeInTheDocument()
  })

  it('시편 추가가 남아 있다', async () => {
    show()
    await screen.findByText('MD_01')
    expect(screen.getByRole('button', { name: /시편 추가/ })).toBeInTheDocument()
  })

  it('표로 시험 넣기가 남아 있다 — 시험 쪽에서', async () => {
    // **곡선 없는 시험도 데이터다.** 기존 표에 쌓인 것을 못 가져오면 사용자가
    // 옮겨오지 않는다. 자리만 시험 열로 옮겼지 없앤 것이 아니다.
    screenWidth(true)
    show()
    await screen.findByText('MD_01')
    expect(screen.getByRole('button', { name: /표로 시험 입력/ })).toBeInTheDocument()
  })

  it('「파일 여러 개 업로드」 는 있는 주소로 간다 — 전역 일괄 등록', async () => {
    // `/tests/upload` 가 부서 스코프에만 있어 「없는 페이지」 였다(VOC 2026-09-13).
    // 링크와 라우터가 같은 주소를 말하는지를 라우터 정의로 본다.
    screenWidth(true)
    show()
    await screen.findByText('MD_01')
    const link = screen.getByRole('link', { name: /파일 여러 개 업로드/ })
    expect(link.getAttribute('href')).toMatch(/^\/tests\/upload\?material=/)
    const { router } = await import('@/routes/router')
    const paths = new Set<string>()
    const walk = (routes: { path?: string; children?: unknown[] }[], base: string) => {
      for (const route of routes) {
        const here = route.path ? `${base}/${route.path}`.replace(/\/+/g, '/') : base
        if (route.path) paths.add(here)
        if (route.children) walk(route.children as typeof routes, here)
      }
    }
    walk(router.routes as { path?: string; children?: unknown[] }[], '')
    expect(paths.has('/tests/upload')).toBe(true)
  })

  it('시편 줄마다 편집 · 삭제가 있다', async () => {
    show()
    await screen.findByText('MD_01')
    expect(screen.getAllByTitle('시편 편집')).toHaveLength(2)
    expect(screen.getAllByTitle('시편 삭제')).toHaveLength(2)
  })

  it('시험이 남은 시편도 지운다 — 시험 칸을 켜야, 거절은 창 안에 보인다', async () => {
    // **전에는 「시험을 먼저 지우세요」 였다**(2026-10-04 ~ 10-20). 잘못 올린 시험 열 건이면
    // 열 번 지우고 나서야 시편을 지웠다(사용자 보고). 이제 재료 · 시료와 같은 창이다.
    specimenDeletePlan.mockResolvedValue({ specimens: 1, test_runs: 2, blocked: [] })
    removeSpecimens.mockRejectedValue(new Error('서버가 지우기를 거절했습니다'))
    const user = userEvent.setup()
    show()
    await screen.findByText('MD_01')
    const row = screen.getByText('MD_01').closest('tr') as HTMLElement
    await user.click(within(row).getByTitle('시편 삭제'))

    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByText(/곡선과 처리 결과가 여기 매달려/)).toBeInTheDocument()
    expect(specimenDeletePlan).toHaveBeenCalledWith(['p1'])
    expect(dialog).toHaveTextContent('MD_01')
    expect(dialog).not.toHaveTextContent('지울 수 없습니다')

    const button = within(dialog).getByRole('button', { name: '삭제' })
    expect(button).toBeDisabled()
    await user.click(within(dialog).getByRole('checkbox'))
    await user.click(button)
    await waitFor(() => expect(removeSpecimens).toHaveBeenCalledWith(['p1'], true))
    expect(await within(dialog).findByText('서버가 지우기를 거절했습니다')).toBeInTheDocument()
    // 옛 문(`DELETE /specimens/{id}`)은 안 부른다 — 그것은 시험이 남으면 막는다.
    expect(removeSpecimen).not.toHaveBeenCalled()
  })
})

describe('시료 삭제 (2026-10-20)', () => {
  // **시편 · 시험이 달린 시료도 지운다 — 물어본 뒤에.** 전에는 「시편이 남아 있어 지울 수
  // 없습니다」 를 적어 놓고도 확인을 받았고, 누르면 서버가 거절해 아무 일도 없었다(사용자 보고).
  function showWith(onChanged: () => void) {
    render(
      <MemoryRouter>
        <SampleExplorer
          materialId="m1"
          samples={SAMPLES as never}
          onChanged={onChanged}
          onAddSample={() => {}}
        />
      </MemoryRouter>
    )
  }

  it('시험이 달려 있으면 그 칸을 켜야 지우고, 켜면 시험과 함께 지운다', async () => {
    sampleDeletePlan.mockResolvedValue({ sample_name: 'SECC_1.0__01', specimens: 2, test_runs: 1 })
    removeSampleCascade.mockResolvedValue({ sample_name: 'SECC_1.0__01', specimens: 2, test_runs: 1 })
    const onChanged = vi.fn()
    const user = userEvent.setup()
    showWith(onChanged)
    await screen.findByText('MD_01')
    await user.click(screen.getByRole('button', { name: 'SECC_1.0__01 삭제' }))

    const dialog = await screen.findByRole('dialog')
    // **서버가 센 것이 그려진 뒤에 본다.**
    expect(await within(dialog).findByText(/곡선과 처리 결과가 여기 매달려/)).toBeInTheDocument()
    expect(dialog).toHaveTextContent('시편 2건')
    expect(dialog).not.toHaveTextContent('지울 수 없습니다')
    expect(sampleDeletePlan).toHaveBeenCalledWith('s1')

    const button = within(dialog).getByRole('button', { name: '삭제' })
    expect(button).toBeDisabled()
    await user.click(within(dialog).getByRole('checkbox'))
    await user.click(button)

    await waitFor(() => expect(removeSampleCascade).toHaveBeenCalledWith('s1', true))
    await waitFor(() => expect(onChanged).toHaveBeenCalled())
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('시험이 없으면 칸 없이 시편과 함께 지운다', async () => {
    sampleDeletePlan.mockResolvedValue({ sample_name: 'SECC_1.0__02', specimens: 1, test_runs: 0 })
    removeSampleCascade.mockResolvedValue({ sample_name: 'SECC_1.0__02', specimens: 1, test_runs: 0 })
    const user = userEvent.setup()
    showWith(() => {})
    await screen.findByText('MD_01')
    await user.click(screen.getByRole('button', { name: 'SECC_1.0__02 삭제' }))

    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByText(/함께 사라집니다/)).toBeInTheDocument()
    expect(within(dialog).queryByRole('checkbox')).not.toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: '삭제' }))
    await waitFor(() => expect(removeSampleCascade).toHaveBeenCalledWith('s2', false))
  })

  it('서버가 거절하면 창 안에 그 이유가 보인다', async () => {
    sampleDeletePlan.mockResolvedValue({ sample_name: 'SECC_1.0__02', specimens: 1, test_runs: 0 })
    removeSampleCascade.mockRejectedValue(new Error('아래에 남의 자료가 있어 통째로 지울 수 없습니다'))
    const user = userEvent.setup()
    showWith(() => {})
    await screen.findByText('MD_01')
    await user.click(screen.getByRole('button', { name: 'SECC_1.0__02 삭제' }))
    const dialog = await screen.findByRole('dialog')
    await within(dialog).findByText(/함께 사라집니다/)
    await user.click(within(dialog).getByRole('button', { name: '삭제' }))
    expect(await within(dialog).findByText(/남의 자료가 있어/)).toBeInTheDocument()
  })
})

describe('시편 골라 지우기 (2026-10-20)', () => {
  // 사용자 보고: 잘못된 옵션으로 올린 시험을 치우려면 시험을 하나씩 지운 뒤에야 시편을 지울 수
  // 있었다. 시편 표에서 고르고(실패한 것은 한 번에), 매달린 시험까지 함께 지운다.
  beforeEach(() => {
    specimens.mockImplementation(() =>
      Promise.resolve([
        specimen('p1', 'MD_01', 'MD', 2, 1),
        specimen('p2', 'TD_01', 'TD'),
        specimen('p3', 'DD_01', 'DD', 1, 1),
      ])
    )
  })

  it('「실패가 있는 시편 고르기」 가 실패한 시편만 고르고, 고른 것을 함께 지운다', async () => {
    specimenDeletePlan.mockResolvedValue({
      specimens: 1,
      test_runs: 2,
      blocked: [{ id: 'p3', name: 'DD_01', reason: '아래에 남의 자료가 있습니다: 시험 1건(보라)' }],
    })
    removeSpecimens.mockResolvedValue({
      specimens: 1,
      test_runs: 2,
      blocked: [{ id: 'p3', name: 'DD_01', reason: '아래에 남의 자료가 있습니다: 시험 1건(보라)' }],
    })
    const onChanged = vi.fn()
    const user = userEvent.setup()
    render(
      <MemoryRouter>
        <SampleExplorer
          materialId="m1"
          samples={SAMPLES as never}
          onChanged={onChanged}
          onAddSample={() => {}}
        />
      </MemoryRouter>
    )
    await screen.findByText('MD_01')

    await user.click(screen.getByRole('button', { name: /실패가 있는 시편 고르기 \(2\)/ }))
    expect(screen.getByRole('checkbox', { name: 'MD_01 선택' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'DD_01 선택' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'TD_01 선택' })).not.toBeChecked()
    expect(screen.getByText('2건')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '삭제' }))
    const dialog = await screen.findByRole('dialog')
    // **서버가 센 것이 그려진 뒤에 본다.** 막힌 것은 누구의 무엇 때문인지 함께.
    expect(await within(dialog).findByText(/지우지 않는 것 1건/)).toBeInTheDocument()
    expect(dialog).toHaveTextContent('시험 1건(보라)')
    expect(dialog).toHaveTextContent('고른 시편 2건')
    expect(specimenDeletePlan).toHaveBeenCalledWith(['p1', 'p3'])

    await user.click(within(dialog).getByRole('checkbox'))
    await user.click(within(dialog).getByRole('button', { name: '삭제' }))
    await waitFor(() => expect(removeSpecimens).toHaveBeenCalledWith(['p1', 'p3'], true))
    // **무엇을 지웠고 무엇이 남았는지** 말한다.
    expect(
      await screen.findByText('시편 1개(시험 2건)를 지웠습니다. 못 지운 것 1개는 남았습니다.')
    ).toBeInTheDocument()
    expect(onChanged).toHaveBeenCalled()
  })

  it('고른 것이 전부 막히면 삭제가 안 눌린다', async () => {
    specimenDeletePlan.mockResolvedValue({
      specimens: 0,
      test_runs: 0,
      blocked: [{ id: 'p2', name: 'TD_01', reason: '고칠 권한이 없습니다' }],
    })
    const user = userEvent.setup()
    show()
    await screen.findByText('MD_01')
    await user.click(screen.getByRole('checkbox', { name: 'TD_01 선택' }))
    await user.click(screen.getByRole('button', { name: '삭제' }))
    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByText('지울 수 있는 것이 없습니다.')).toBeInTheDocument()
    expect(dialog).toHaveTextContent('고칠 권한이 없습니다')
    expect(within(dialog).getByRole('button', { name: '삭제' })).toBeDisabled()
  })

  it('고르는 칸을 눌러도 줄이 펼쳐지지 않는다', async () => {
    // 고르려다 시험이 펼쳐지면 표가 출렁여, 다음 칸이 손 밑에서 비켜 간다.
    const user = userEvent.setup()
    show()
    await screen.findByText('MD_01')
    await user.click(screen.getByRole('checkbox', { name: 'MD_01 선택' }))
    expect(screen.queryByText(/시험 목록:/)).not.toBeInTheDocument()
  })
})

describe('선택', () => {
  it('시료를 바꾸면 그 시료의 시편으로 갈린다', async () => {
    const user = userEvent.setup()
    show()
    await screen.findByText('MD_01')

    await user.click(screen.getByText('SECC_1.0__02'))
    expect(await screen.findByText('DD_01')).toBeInTheDocument()
    expect(screen.queryByText('MD_01')).not.toBeInTheDocument()
  })

  it('시료를 바꾸는 순간 남의 시편의 시험이 사라진다', async () => {
    // **불러오는 동안이 문제다.** 새 시편 목록이 오기 전까지 옛 목록이 화면에
    // 남아 있고, 그때 고른 시편도 여전히 찾아진다 — 즉 **남의 시료 화면에 앞
    // 시편의 시험이 떠 있는다.** 목록이 갈리고 나면 저절로 풀리므로, 이 시험은
    // 갈리기 **전** 을 봐야 무는다(그러지 않으면 효과를 지워도 통과한다).
    let release: (value: unknown[]) => void = () => {}
    specimens.mockImplementation((sampleId: string) =>
      sampleId === 's1'
        ? Promise.resolve([specimen('p1', 'MD_01', 'MD', 2), specimen('p2', 'TD_01', 'TD')])
        : new Promise((resolve) => {
            release = resolve as (value: unknown[]) => void
          })
    )

    const user = userEvent.setup()
    show()
    await user.click(await screen.findByText('MD_01'))
    expect(await screen.findByText(/시험 목록: MD_01/)).toBeInTheDocument()

    await user.click(screen.getByText('SECC_1.0__02'))
    // 아직 새 목록이 안 왔다. 그래도 앞 시편의 시험은 이미 없어야 한다.
    expect(screen.queryByText(/시험 목록:/)).not.toBeInTheDocument()

    release([specimen('p3', 'DD_01', 'DD')])
    expect(await screen.findByText('DD_01')).toBeInTheDocument()
  })
})

describe('시험 보이는 자리', () => {
  it('넓으면 옆에서, 좁으면 줄 안에서 — 고르기 전까지는 폭이 정한다', async () => {
    // **매번 사람에게 시킬 판단이 아니다.** 넓으면 옆에 띄우는 편이 낫고(시편을
    // 바꿔 가며 견준다), 좁으면 줄 안에서 펼치는 것 말고 길이 없다.
    screenWidth(true)
    show()
    await screen.findByText('MD_01')
    expect(screen.getByRole('button', { name: /옆에서/ })).toHaveAttribute(
      'aria-pressed',
      'true'
    )
  })

  it('열기만 한 것은 고른 것이 아니다 — 옛 값에 안 끌린다', async () => {
    // 앞 판은 마운트에서 지금 모드를 적었다. 그 값이 사람의 뜻 행세를 하면
    // **창을 늘려도 모드가 안 바뀐다** — 실제로 그렇게 났다(2026-08-30).
    localStorage.setItem('mnx.sampleExplorer.mode', 'inline')
    screenWidth(true)
    show()
    await screen.findByText('MD_01')
    expect(screen.getByRole('button', { name: /옆에서/ })).toHaveAttribute(
      'aria-pressed',
      'true'
    )
  })

  it('고르고 나면 그 뜻이 이긴다', async () => {
    // 넓은 화면에서 일부러 「줄 안에서」 를 고른 사람에게, 창을 늘렸다고 되돌려
    // 놓으면 그건 고른 것을 무시하는 것이다.
    const user = userEvent.setup()
    screenWidth(true)
    show()
    await screen.findByText('MD_01')
    await user.click(screen.getByRole('button', { name: /줄 안에서/ }))

    expect(localStorage.getItem('mnx.sampleExplorer.mode.choice')).toBe('inline')
    expect(screen.getByRole('button', { name: /줄 안에서/ })).toHaveAttribute(
      'aria-pressed',
      'true'
    )
  })

  it('두 모드를 고를 수 있다 — 어느 쪽이 나은지는 써 봐야 안다', async () => {
    const user = userEvent.setup()
    show()
    await screen.findByText('MD_01')

    const side = screen.getByRole('button', { name: /옆에서/ })
    await user.click(side)
    expect(side).toHaveAttribute('aria-pressed', 'true')

    // 옆 모드에서는 고르기 전에도 그 자리가 무엇인지 말한다.
    expect(screen.getByText(/시편을 고르면 그 시험이 여기 뜹니다/)).toBeInTheDocument()

    await user.click(screen.getByText('MD_01'))
    await waitFor(() =>
      expect(screen.getByText(/시험 목록: MD_01/)).toBeInTheDocument()
    )
  })
})

describe('시험 수', () => {
  it('수만 세지 않고 채택까지 말한다', async () => {
    // 3건인데 채택이 0 이면 그 시편은 아직 물성을 못 낸 것이다.
    show()
    const row = (await screen.findByText('MD_01')).closest('tr') as HTMLElement
    expect(within(row).getByText(/시험 2/)).toBeInTheDocument()
    expect(within(row).getByText(/채택 1/)).toBeInTheDocument()
  })
})

describe('일이 붙는 자리', () => {
  /**
   * **일은 그 대상이 있는 열에서 한다** (2026-08-30).
   *
   * 전에는 시료 편집·밀시트·삭제와 시편 추가가 **모두 가운데(시편) 열 머리**에
   * 몰려 있었고, 시료 추가는 아예 화면 맨 위에 있었다. 그러면 「이 편집이 시료를
   * 고치는 건지 시편을 고치는 건지」 가 자리로 안 드러나, 누를 때마다 글자를
   * 읽어 확인하게 된다.
   *
   * 자리가 층을 말하게 한다: 시료의 일은 시료 목록 열에, 시편의 일은 시편 표 열에.
   */
  const columnOf = (name: string | RegExp) => {
    const button = screen.getByRole('button', { name })
    // 열은 그리드의 직계 자식이다.
    return button.closest('.space-y-1, .min-w-0')
  }

  it('시료의 일은 시료 목록 열에 있다', async () => {
    show()
    await screen.findByText('MD_01')
    const list = columnOf(/시료 추가/)
    expect(list).not.toBeNull()
    // 편집·밀시트·삭제가 같은 열에 있어야 한다 — 셋 다 시료에 거는 일이다.
    expect(columnOf('SECC_1.0__01 편집')).toBe(list)
    expect(columnOf(/밀시트/)).toBe(list)
    expect(columnOf('SECC_1.0__01 삭제')).toBe(list)
  })

  it('시편의 일은 시편 표 열에 있다', async () => {
    show()
    await screen.findByText('MD_01')
    const table = columnOf(/시편 추가/)
    expect(table).not.toBeNull()
    // **두 열이 서로 다른 자리다.** 같으면 옮긴 뜻이 없다.
    expect(table).not.toBe(columnOf(/시료 추가/))
  })

  it('시험을 넣는 일은 시험 쪽에 있다', async () => {
    // **시편을 더하는 일과 시험을 더하는 일은 다른 층이다.** 나란히 두면 한
    // 묶음처럼 보이고, 그러면 「시편을 넣는 김에 시험도」 로 읽힌다.
    screenWidth(true)
    show()
    await screen.findByText('MD_01')
    const bulk = screen.getByRole('button', { name: /표로 시험 입력/ })
    const add = screen.getByRole('button', { name: /시편 추가/ })
    expect(bulk.closest('.min-w-0')).not.toBe(add.closest('.min-w-0'))
  })

  it('밀시트는 고른 시료의 것이다', async () => {
    // 줄마다 붙일 일이 아니다 — 한 시료에 밀시트는 하나이고, 그것을 보는 것은
    // 고르고 나서 하는 일이다.
    show()
    await screen.findByText('MD_01')
    expect(screen.getAllByRole('button', { name: /밀시트/ })).toHaveLength(1)
  })
})

describe('보기 모드에 따라', () => {
  it('줄 안에서 모드에도 표로 시험 넣기가 있다', async () => {
    // **모드를 바꿨다고 기능이 없어지면 안 된다.** 그 모드에는 시험 열이 없으므로
    // 시편 열 머리에 둔다 — 자리는 옮기되 길은 남긴다.
    screenWidth(false)
    show()
    await screen.findByText('MD_01')
    expect(screen.getByRole('button', { name: /표로 시험 입력/ })).toBeInTheDocument()
  })

  it('두 모드에서 한 번씩만 나온다', async () => {
    // 둘 다 그리면 같은 일이 두 자리에 있고, 그때 어느 쪽이 진짜인지 모른다.
    screenWidth(true)
    show()
    await screen.findByText('MD_01')
    expect(screen.getAllByRole('button', { name: /표로 시험 입력/ })).toHaveLength(1)
  })
})

describe('주소가 가리킨 자리를 연다', () => {
  // 시편에는 제 화면이 없다 — 여기 안에 산다. 그래서 밖에서 「그 시편으로」
  // 보내려면 이 자리를 열어 주는 수밖에 없다(2026-09-11 지적).
  it('그 시료를 고르고 그 시편을 펼친다', async () => {
    specimens.mockResolvedValue([specimen('sp9', 'SECC_1.0__02_TD_01', 'TD', 1)])
    show({ sample: 's2', specimen: 'sp9' })

    // 첫 시료가 아니라 지목받은 시료를 읽는다.
    await waitFor(() => expect(specimens).toHaveBeenCalledWith('s2'))
    expect(await screen.findByText('시험 목록: SECC_1.0__02_TD_01')).toBeInTheDocument()
  })

  it('지목이 없으면 전과 같이 첫 시료만 연다', async () => {
    specimens.mockResolvedValue([specimen('sp1', 'SECC_1.0__01_MD_01', 'MD', 1)])
    show()

    // **데이터가 화면에 닿은 뒤에 「없다」 를 본다**(2026-11-28 전반 점검) — 호출만 기다리면 응답이
    // 늦는 머신에서 빈 화면을 보고 틀린 이유로 통과한다.
    expect(await screen.findByText('SECC_1.0__01_MD_01')).toBeInTheDocument()
    expect(screen.queryByText(/시험 목록:/)).not.toBeInTheDocument()
  })
})
