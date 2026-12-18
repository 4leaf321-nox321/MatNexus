/**
 * 물성 분석 — **숫자가 왜 이 수인지 화면이 말하는가.**
 *
 * 무는 자리를 「탭이 열린다」 보다 **「빠진 건수를 말한다」**·「1건이면 흩어짐을 안
 * 적는다」·「빈 칸과 0을 구별한다」 에 둔다. 앞엣것은 눈에 보이지만, 뒤엣것은
 * 조용히 틀린 수를 읽게 만든다.
 */

import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import AnalysisPage from '@/modules/statistics/AnalysisPage'
import { show } from '@/modules/statistics/analysisFormat'

const compare = vi.fn()
const distribution = vi.fn()
const specGap = vi.fn()
const trend = vi.fn()
const coverage = vi.fn()
const materials = vi.fn()
const cardItemSummary = vi.fn()

vi.mock('@/modules/statistics/analysisApi', async () => {
  const actual = await vi.importActual<typeof import('@/modules/statistics/analysisApi')>(
    '@/modules/statistics/analysisApi'
  )
  return {
    ...actual,
    analysisApi: {
      compare: (...a: unknown[]) => compare(...a),
      distribution: (...a: unknown[]) => distribution(...a),
      specGap: (...a: unknown[]) => specGap(...a),
      trend: (...a: unknown[]) => trend(...a),
      coverage: (...a: unknown[]) => coverage(...a),
      materials: (...a: unknown[]) => materials(...a),
      cardItemSummary: (...a: unknown[]) => cardItemSummary(...a),
    },
  }
})

function mount(tab = 'compare') {
  return render(
    <MemoryRouter initialEntries={[`/compare?tab=${tab}`]}>
      <Routes>
        <Route path="/compare" element={<AnalysisPage />} />
      </Routes>
    </MemoryRouter>
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  compare.mockResolvedValue({ materials: [], scalars: [], skipped_unadopted: 0 })
  distribution.mockResolvedValue({
    group_by: 'family',
    selected: [],
    groups: [],
    scalars: [],
    skipped_unadopted: 0,
  })
  specGap.mockResolvedValue({ rows: [], unmatched_items: [] })
  trend.mockResolvedValue({
    scalar_key: '',
    scalar_label: '',
    si_unit: '1',
    group_by: 'division',
    series: [],
    scalars: [],
    skipped_unadopted: 0,
  })
  coverage.mockResolvedValue({ test_types: [], groups: [] })
  materials.mockResolvedValue([])
  cardItemSummary.mockResolvedValue({
    columns: [],
    groups: [],
    material_total: 0,
    card_material_count: 0,
    source_only_count: 0,
  })
})

describe('탭', () => {
  it('여섯이 서고 비교가 기본이다', async () => {
    mount()
    for (const name of ['재료 비교', '카드 항목', '분포', '사양 대비', '추이', '커버리지']) {
      expect(screen.getByRole('tab', { name })).toBeInTheDocument()
    }
    expect(await screen.findByText(/재료 선택.*담아 주세요/)).toBeInTheDocument()
  })
})

describe('재료 비교', () => {
  it('고른 것만 세고, 1건이면 흩어짐을 안 적는다', async () => {
    materials.mockResolvedValue([
      {
        material_id: 'm1',
        material_name: 'SECC_1.0',
        family: 'Metal',
        category: 'Steel',
        scalar_count: 1,
        run_count: 3,
      },
    ])
    compare.mockResolvedValue({
      materials: [
        {
          material_id: 'm1',
          material_name: 'SECC_1.0',
          family: 'Metal',
          scalars: [
            {
              scalar_key: 'tensile_strength',
              scalar_label: '인장강도',
              si_unit: 'Pa',
              count: 1,
              mean: 300e6,
              sample_sd: null,
              minimum: 300e6,
              maximum: 300e6,
            },
          ],
        },
      ],
      scalars: [],
      skipped_unadopted: 2,
    })
    const user = userEvent.setup()
    mount()
    // **자유 입력이 아니라 목록이다** — 물성이 있는 재료만 뜬다.
    await user.click(screen.getByRole('button', { name: '재료 선택' }))
    await user.click(await screen.findByRole('button', { name: /SECC_1\.0/ }))
    await waitFor(() => expect(compare).toHaveBeenCalledWith(['m1']))
    await user.click(screen.getByRole('button', { name: '1개 담고 닫기' }))

    // **1건이면 ± 가 없다** — 0 을 적으면 「완벽히 일정」 으로 읽힌다.
    const cell = await screen.findByText('n=1')
    expect(cell.textContent).not.toContain('±')
    // **빠진 건수를 말한다** — 조용히 빼면 n 이 왜 이 수인지 모른다.
    expect(screen.getByText(/채택되지 않아 2건이 빠졌습니다/)).toBeInTheDocument()
  })
})

describe('분포', () => {
  const SPREAD = {
    count: 4,
    minimum: 1e8,
    q1: 2e8,
    median: 3e8,
    q3: 4e8,
    maximum: 5e8,
    mean: 3e8,
    outliers: [9e8],
  }

  it('고른 항목마다 열이 서고, 2건 미만은 그렇게 말한다', async () => {
    distribution.mockResolvedValue({
      group_by: 'family',
      selected: [
        { key: 'tensile_strength', label: '인장강도', si_unit: 'Pa', count: 5 },
        { key: 'youngs_modulus', label: '탄성계수', si_unit: 'Pa', count: 4 },
      ],
      groups: [{ group: 'Metal', cells: { tensile_strength: SPREAD, youngs_modulus: null } }],
      scalars: [
        { key: 'tensile_strength', label: '인장강도', si_unit: 'Pa', count: 5 },
        { key: 'youngs_modulus', label: '탄성계수', si_unit: 'Pa', count: 4 },
      ],
      skipped_unadopted: 0,
    })
    mount('distribution')
    // 열이 둘이다 — 「인장강도와 탄성계수를 나란히」.
    expect(await screen.findByText('인장강도 (MPa)')).toBeInTheDocument()
    expect(screen.getByText('탄성계수 (MPa)')).toBeInTheDocument()
    // 2건 미만은 상자를 안 그린다 — 0 을 그리면 「일정하다」 로 읽힌다.
    expect(screen.getByText('2건 미만')).toBeInTheDocument()
    // 이상치 수가 보인다 — 그것이 곧 재시험 후보다.
    expect(screen.getByText(/이상치 1/)).toBeInTheDocument()
  })

  it('사업부로는 못 묶는다 — 흩어짐은 재료의 성질이다', async () => {
    distribution.mockResolvedValue({
      group_by: 'family',
      selected: [{ key: 'tensile_strength', label: '인장강도', si_unit: 'Pa', count: 5 }],
      groups: [{ group: 'Metal', cells: { tensile_strength: SPREAD } }],
      scalars: [{ key: 'tensile_strength', label: '인장강도', si_unit: 'Pa', count: 5 }],
      skipped_unadopted: 0,
    })
    mount('distribution')
    await screen.findByText('Metal')
    expect(screen.queryByRole('button', { name: '사업부' })).not.toBeInTheDocument()
  })

  it('값 축을 로그로 바꾸면 상자 자리가 로그로 잡히고, 0 이하 값이 있는 열은 선형이라고 적는다', async () => {
    // 1e8 · 1e9 · 1e10 이 로그 눈금에서는 같은 간격이다 — 중앙(1e9)이 한가운데(50%)에 선다.
    const DECADE = { ...SPREAD, minimum: 1e8, q1: 3e8, median: 1e9, q3: 3e9, maximum: 1e10, outliers: [] }
    const SIGNED = { ...SPREAD, minimum: -5, q1: 0, median: 1, q3: 2, maximum: 4, outliers: [] }
    distribution.mockResolvedValue({
      group_by: 'family',
      selected: [
        { key: 'tensile_strength', label: '인장강도', si_unit: 'Pa', count: 5 },
        { key: 'strain_shift', label: '보정량', si_unit: '1', count: 5 },
      ],
      groups: [{ group: 'Metal', cells: { tensile_strength: DECADE, strain_shift: SIGNED } }],
      scalars: [
        { key: 'tensile_strength', label: '인장강도', si_unit: 'Pa', count: 5 },
        { key: 'strain_shift', label: '보정량', si_unit: '1', count: 5 },
      ],
      skipped_unadopted: 0,
    })
    mount('distribution')
    await screen.findByText('Metal')
    const medianAt = () => {
      const svg = screen.getAllByRole('img', { name: '흩어짐' })[0]
      // 세 번째 요소가 중앙값 선이다(수염 → 상자 → 중앙).
      return Number(svg.querySelectorAll('line')[1].getAttribute('x1'))
    }
    expect(medianAt()).toBeCloseTo(((1e9 - 1e8) / (1e10 - 1e8)) * 100, 3)
    await userEvent.click(
      within(screen.getByRole('group', { name: '값 축 눈금' })).getByRole('button', { name: '로그' })
    )
    expect(medianAt()).toBeCloseTo(50, 3)
    expect(screen.getByText('0 이하 값이 있어 선형')).toBeInTheDocument()
  })
})

describe('사양 대비', () => {
  const ROW = {
    material_id: 'm1',
    material_name: 'SECC_1.0',
    item: '인장강도',
    declared_si: 200e6,
    declared_source: 'datasheet',
    declared_reference: 'KS D 3512',
    temperature_k: 293.15,
    measured_mean: 310e6,
    measured_count: 3,
    measured_unknown_temperature: 0,
    measured_other_temperature: 0,
    si_unit: 'Pa',
    gap_ratio: 0.55,
  }

  it('부호로 방향을 말하고, 못 견준 항목을 숨기지 않는다', async () => {
    specGap.mockResolvedValue({ rows: [ROW], unmatched_items: ['열전도율'] })
    mount('spec')
    expect(await screen.findByText('+55.0%')).toBeInTheDocument()
    expect(screen.getByText(/못 견준 항목: 열전도율/)).toBeInTheDocument()
    // **값 옆에 단위.** 줄마다 항목이 달라 머리에 단위를 못 두는 표다 — 숫자만 있으면
    // Pa 인지 MPa 인지 짐작해야 한다(2026-09-14 지적).
    expect(screen.getByText('200.0 MPa')).toBeInTheDocument()
    expect(screen.getByText(/310\.0 MPa/)).toBeInTheDocument()
    // 온도도 표시 단위로 — K 를 그대로 적지 않는다.
    expect(screen.getByText('20 °C')).toBeInTheDocument()
  })

  it('처리에서 넣은 탄성계수를 잰 값에서 뺐으면 그 수를 말한다', async () => {
    // 2026-12-18: 「직접 입력」 으로 친 E · 재료에 적은 E 는 잰 값이 아니다 — 서버가 빼고 수를
    // 준다. 말하지 않으면 n 이 왜 줄었는지 모른다.
    specGap.mockResolvedValue({ rows: [ROW], unmatched_items: [], entered_count: 2 })
    mount('spec')
    expect(
      await screen.findByText(/처리에서 넣은 탄성계수 2건은 잰 값이 아니라 뺐습니다/)
    ).toBeInTheDocument()
    expect(screen.getByText('+55.0%')).toBeInTheDocument()
  })

  it('견준 온도와 미기재 · 다른 온도의 수를 보이고, 그 온도의 잰 값이 없는 줄을 「차이 없음」 과 가른다', async () => {
    specGap.mockResolvedValue({
      rows: [
        { ...ROW, measured_count: 3, measured_unknown_temperature: 1, measured_other_temperature: 2 },
        {
          ...ROW,
          material_id: 'm2',
          material_name: 'SPCC_1.0',
          temperature_k: 673.15,
          measured_mean: null,
          measured_count: 0,
          measured_other_temperature: 4,
          gap_ratio: null,
        },
        { ...ROW, material_id: 'm3', material_name: 'SGCC_1.0', temperature_k: null },
      ],
      unmatched_items: [],
    })
    mount('spec')
    const hot = (await screen.findByRole('link', { name: 'SPCC_1.0' })).closest('tr')!
    // **평균 · 차이를 지어 내지 않는다** — 0 % 로 적으면 「선언과 같다」 로 읽힌다.
    expect(within(hot).getByText('견줄 잰 값 없음')).toBeInTheDocument()
    expect(within(hot).getByText('—')).toBeInTheDocument()
    expect(within(hot).queryByText(/%$/)).not.toBeInTheDocument()
    expect(within(hot).getByText('400 °C')).toBeInTheDocument()
    expect(within(hot).getByText('다른 온도 4건 뺌')).toBeInTheDocument()

    const room = screen.getByRole('link', { name: 'SECC_1.0' }).closest('tr')!
    // 미기재를 넣었으면 그렇게 말한다 — n=3 가운데 1건은 온도를 모르고 견준 것이다.
    expect(within(room).getByText('시험 온도 미기재 1건 포함 · 다른 온도 2건 뺌')).toBeInTheDocument()

    // 선언에 온도가 없으면 상온으로 봤다고 적는다 — 상온이라고 지어 적지 않는다.
    const unknown = screen.getByRole('link', { name: 'SGCC_1.0' }).closest('tr')!
    expect(within(unknown).getByText('미기재 · 상온으로 봄')).toBeInTheDocument()
  })
})

describe('추이', () => {
  it('열이 연도라 머리 첫 칸에 항목과 단위를 적는다', async () => {
    trend.mockResolvedValue({
      scalar_key: 'youngs_modulus',
      scalar_label: '탄성계수',
      si_unit: 'Pa',
      group_by: 'division',
      series: [
        { key: 'a', label: '전장', points: [{ period: '2025', mean: 205e9, count: 4 }] },
      ],
      scalars: [{ key: 'youngs_modulus', label: '탄성계수', si_unit: 'Pa', count: 4 }],
      skipped_unadopted: 0,
    })
    mount('trend')
    expect(await screen.findByText('탄성계수 (MPa)')).toBeInTheDocument()
    // 항목 고르기에도 단위가 붙는다.
    expect(screen.getByRole('option', { name: /탄성계수 \(MPa\) · 4건/ })).toBeInTheDocument()
  })
})

describe('커버리지', () => {
  it('빈 칸과 0건을 구별한다', async () => {
    coverage.mockResolvedValue({
      test_types: [
        { key: 'tensile', label: '인장' },
        { key: 'dma', label: 'DMA' },
      ],
      groups: [
        {
          family: 'Metal',
          category: 'Steel',
          material_count: 4,
          // DMA 는 아예 없다 — **빈 칸이 요점이다.**
          cells: { tensile: { run_count: 9, adopted_count: 6, material_count: 2 } },
        },
      ],
    })
    mount('coverage')
    // **행은 재료가 아니라 분류다.**
    expect(await screen.findByText('Metal')).toBeInTheDocument()
    expect(screen.getByText('Steel')).toBeInTheDocument()
    // 4개 중 2개만 쟀다 — 「쟀다」 로 읽히면 안 된다.
    expect(screen.getByText('2/4')).toBeInTheDocument()
    expect(screen.getByText('(6)')).toBeInTheDocument()
    // 빈 칸은 0 이 아니라 점이다 — 0 을 적으면 「쟀는데 0건」 으로 읽힌다.
    expect(screen.getByText('·')).toBeInTheDocument()
  })
})

describe('show', () => {
  it('SI 를 표시 단위로 바꾸고 자릿수를 크기에 맞춘다', () => {
    // Pa → MPa. **라벨에 단위를 손으로 안 적는다**(shared/units).
    expect(show(310e6, 'Pa')).toBe('310.0')
    expect(show(0, 'Pa')).toBe('0')
  })
})
