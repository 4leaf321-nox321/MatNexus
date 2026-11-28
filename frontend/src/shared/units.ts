/**
 * 표시 단위 — 저장은 SI, 화면은 실무 단위.
 *
 * **`shared` 에 있는 이유:** 시험(차트·요약값·시험종류 편집)·처리(입력 칸·스칼라)·
 * 단위 화면이 전부 이 표를 쓴다. 시험 모듈 안에 두었더니 나머지가 시험을 직접
 * 부르게 됐다 — 경계 검사가 그것을 잡았다. 이 파일은 **아무 도메인도 import 하지
 * 않는다**(순수 표와 함수). 그래서 shared 에 있어도 "공통이 도메인을 아는" 문제가
 * 생기지 않는다.
 *
 * 백엔드도 같은 배치다 — 환산의 정본은 `matcore/units.py` 이고 모듈 밖에 있다.
 *
 * 서버는 SI 로 준다(m·N·Pa·K). 그대로 그리면 변위가 `0.0200037` 로 보이고, 그런
 * 숫자는 아무도 읽지 않는다. 여기서 표시용으로만 되돌린다.
 *
 * **환산은 화면에서만 한다.** 값을 서버로 보낼 때는 원래 단위를 명시해 보내고
 * 서버가 SI 로 바꾼다 — 변환 규칙이 두 곳에 있으면 언젠가 갈라진다(ADR 0004).
 */

export interface Display {
  unit: string
  /** SI 값에 곱해 표시 값으로 만든다. */
  factor: number
  /**
   * 곱한 뒤 더한다 — `표시 = SI × factor + offset`.
   *
   * **온도 때문에 필요하다.** 다른 단위는 전부 비례라 배수 하나면 되는데,
   * 섭씨만 원점이 다르다. 오프셋이 없던 동안 DMA 곡선의 온도축이 `298 K` 로
   * 나왔고, 실무에서 그렇게 읽는 사람은 없다.
   */
  offset: number
}

const BY_SI: Record<string, Display> = {
  m: { unit: 'mm', factor: 1000, offset: 0 },
  // 각도. 라디안으로 보여 주면 아무도 안 읽는다 — 규격서도 7°·90° 로 적는다.
  rad: { unit: '°', factor: 57.29577951308232, offset: 0 },
  // 단면적. CAE 입력은 mm² 다 — 1e-5 를 치라고 하면 사람이 자릿수를 센다.
  m2: { unit: 'mm²', factor: 1e6, offset: 0 },
  N: { unit: 'N', factor: 1, offset: 0 },
  Pa: { unit: 'MPa', factor: 1e-6, offset: 0 },
  // 섭씨만 원점이 다르다. 백엔드는 진작 오프셋을 갖고 있었고
  // (`matcore/units.py` 의 `degC`), 화면에만 없었다.
  K: { unit: '°C', factor: 1, offset: -273.15 },
  Hz: { unit: 'Hz', factor: 1, offset: 0 },
  s: { unit: 's', factor: 1, offset: 0 },
  'm/s': { unit: 'mm/min', factor: 60000, offset: 0 },
  '1/s': { unit: '1/s', factor: 1, offset: 0 },
  // **CAE 단위계(mm·N·tonne)에 맞춘다**(v1.88.0). 7850 이 7.85e-9 로 보이는
  // 것이 낯설지만, 이 값을 그대로 덱에 적는 사람들의 단위다 — 화면에서 옮겨
  // 적을 때 1e-12 를 손으로 곱하던 것이 사고의 자리였다.
  // 저장은 그대로 SI(kg/m³)다. 여기는 보여 주는 단위만 정한다.
  'kg/m3': { unit: 'tonne/mm³', factor: 1e-12, offset: 0 },
  '1': { unit: '', factor: 1, offset: 0 },

  // ── 아래는 **SI 가 곧 실무 단위**인 것들 ───────────────────────────────
  //
  // 표에 안 적어도 화면은 SI 를 그대로 그린다(`display` 의 되돌림). 그런데
  // 그러면 「정해서 SI 로 둔 것」과 「빠뜨린 것」이 코드에서 같아 보인다.
  // 길이가 그랬다 — mm 로 정해 두고도 여러 화면이 SI 를 보이고 있었는데,
  // 표만 봐서는 그것이 결정인지 누락인지 알 수 없었다. **적어 둔다.**
  'rad/s': { unit: 'rad/s', factor: 1, offset: 0 },
  // 선팽창계수(CTE). 규격서·핸드북이 `1/K` 로 적는다.
  '1/K': { unit: '1/K', factor: 1, offset: 0 },
  // 비열·열전도율. 폴리머 자료가 `kJ/(kg.K)` 로도 오지만 규격서는 SI 다.
  'J/(kg.K)': { unit: 'J/(kg.K)', factor: 1, offset: 0 },
  'W/(m.K)': { unit: 'W/(m.K)', factor: 1, offset: 0 },

  // ── 아래는 **SI 가 실무 단위가 아니어서** 옮기는 것들 ─────────────────
  //
  // 컴플라이언스는 응력의 역수다. 응력을 MPa 로 보이면서 이쪽만 `1/Pa` 로
  // 두면 같은 물리량의 짝이 화면에서 10⁶ 배 다른 자릿수로 나온다 —
  // `5e-11 1/Pa` 과 `5e-5 1/MPa`. 고르는 목록에는 진작 `1/MPa` 가 있었는데
  // 보여 주는 쪽만 안 따라왔다.
  '1/Pa': { unit: '1/MPa', factor: 1e6, offset: 0 },
  // 질량. **tonne 이 아니다** — 밀도는 CAE 단위계로 보이지만, 질량이 실제로
  // 쓰이는 자리는 DMA 시료량이고 그것은 10 mg 쯤이다. tonne 으로 적으면
  // `1e-11` 이 된다. 덱에 들어가는 값이 아니라 사람이 저울에서 읽는 값이다.
  kg: { unit: 'g', factor: 1000, offset: 0 },
  // --- 문헌 카탈로그의 SI 조합 단위 (2026-09-12) ---
  // 서버 `matcore.units` 에 44개 차원이 한꺼번에 들어왔다 — 문헌 정의 77종(값 7,325건)의
  // 단위를 표가 몰라서 그 물성이 사내 항목에 못 이어지고 검색에서 빠져 있었다.
  // 대부분 SI 를 그대로 보인다. 그 분야가 다른 단위로 읽는 셋만 환산한다
  // (파괴인성 MPa·m^0.5 · 활성화에너지 kJ/mol · 유전강도 kV/mm).
  'N/m': { unit: 'N/m', factor: 1, offset: 0 },
  'J/m2': { unit: 'J/m²', factor: 1, offset: 0 },
  'ohm.m': { unit: 'Ω·m', factor: 1, offset: 0 },
  'ohm': { unit: 'Ω', factor: 1, offset: 0 },
  'S/m': { unit: 'S/m', factor: 1, offset: 0 },
  'Pa.s': { unit: 'Pa·s', factor: 1, offset: 0 },
  'eV': { unit: 'eV', factor: 1, offset: 0 },
  'mol/(m.s.Pa)': { unit: 'mol/(m·s·Pa)', factor: 1, offset: 0 },
  'J/mol': { unit: 'kJ/mol', factor: 1e-3, offset: 0 },
  'm2/s': { unit: 'm²/s', factor: 1, offset: 0 },
  'Pa.m0.5': { unit: 'MPa·m^0.5', factor: 1e-6, offset: 0 },
  'V/m': { unit: 'kV/mm', factor: 1e-6, offset: 0 },
  'A/m': { unit: 'A/m', factor: 1, offset: 0 },
  'kg/(m2.s)': { unit: 'kg/(m²·s)', factor: 1, offset: 0 },
  'T': { unit: 'T', factor: 1, offset: 0 },
  'm2/kg': { unit: 'm²/kg', factor: 1, offset: 0 },
  'V': { unit: 'V', factor: 1, offset: 0 },
  'J': { unit: 'J', factor: 1, offset: 0 },
  'kg/mol': { unit: 'kg/mol', factor: 1, offset: 0 },
  'J/m3': { unit: 'J/m³', factor: 1, offset: 0 },
  'K.m2/W': { unit: 'K·m²/W', factor: 1, offset: 0 },
  'm3/kg': { unit: 'm³/kg', factor: 1, offset: 0 },
  'Pa.s/m': { unit: 'Pa·s/m', factor: 1, offset: 0 },
  'J/m': { unit: 'J/m', factor: 1, offset: 0 },
  'dB': { unit: 'dB', factor: 1, offset: 0 },
  'mol/m3': { unit: 'mol/m³', factor: 1, offset: 0 },
  'C/N': { unit: 'C/N', factor: 1, offset: 0 },
  'J/kg': { unit: 'J/kg', factor: 1, offset: 0 },
  'm/cycle': { unit: 'm/cycle', factor: 1, offset: 0 },
  'm2/mol': { unit: 'm²/mol', factor: 1, offset: 0 },
  'mol/(m3.Pa)': { unit: 'mol/(m³·Pa)', factor: 1, offset: 0 },
  'm3/(m2.s)': { unit: 'm³/(m²·s)', factor: 1, offset: 0 },
  'g/600s': { unit: 'g/600s', factor: 1, offset: 0 },
  'kg/(m.s)': { unit: 'kg/(m·s)', factor: 1, offset: 0 },
  'm2/(V.s)': { unit: 'm²/(V·s)', factor: 1, offset: 0 },
  'mol/(m2.s.Pa)': { unit: 'mol/(m²·s·Pa)', factor: 1, offset: 0 },
  'm3/(N.m)': { unit: 'm³/(N·m)', factor: 1, offset: 0 },
  '1/m3': { unit: '1/m³', factor: 1, offset: 0 },
  'kg/m2': { unit: 'kg/m²', factor: 1, offset: 0 },
  'm3/(m2.s.Pa)': { unit: 'm³/(m²·s·Pa)', factor: 1, offset: 0 },
  'm3/mol': { unit: 'm³/mol', factor: 1, offset: 0 },
  'm3/C': { unit: 'm³/C', factor: 1, offset: 0 },
  'm3/(mol.s)': { unit: 'm³/(mol·s)', factor: 1, offset: 0 },
  'W/m2': { unit: 'W/m²', factor: 1, offset: 0 },
}

/**
 * 단위로는 못 가르고 **차원으로만** 갈리는 것.
 *
 * 변형률과 tan δ 는 저장 단위가 둘 다 `1` 이다 — 물리적으로 둘 다 무차원이라
 * 맞다. 그런데 물성에서 변형률은 2% 로 읽지 0.02 로 읽지 않고, tan δ 는 그 반대다.
 * 단위만 보면 구분할 방법이 없다.
 *
 * `strain` 을 `dimensionless` 의 **별칭 차원**으로 남겨 둔 이유가 이것이다
 * (`matcore/units.DIMENSION_ALIASES`). 차원 검증에서는 같은 것으로 치지만,
 * 사람에게 보여 줄 때는 뜻이 다르다.
 */
const BY_DIMENSION: Record<string, Display> = {
  // **한때 `%` 였다**(v1.88.0 에 무차원으로). 변형률을 2% 로 읽는 것은 시험
  // 성적서의 관습이고, 이 시스템이 값을 넘겨 주는 곳은 솔버 입력이다 —
  // 거기서는 0.02 다. 화면과 덱이 다른 숫자를 보이면 옮겨 적을 때 100배가
  // 난다. 차원 별칭 자체는 남긴다: 뜻이 다르다는 사실은 그대로다.
  strain: { unit: '', factor: 1, offset: 0 },
}

export function display(
  siUnit: string | null | undefined,
  dimension?: string | null
): Display {
  if (dimension) {
    const byDimension = BY_DIMENSION[dimension]
    if (byDimension) return byDimension
  }
  if (!siUnit) return { unit: '', factor: 1, offset: 0 }
  return BY_SI[siUnit] ?? { unit: siUnit, factor: 1, offset: 0 }
}

/** 축 라벨 — `변위 (mm)`. 단위가 없으면 괄호도 없다. */
export function axisLabel(
  label: string,
  siUnit: string | null | undefined,
  dimension?: string | null
): string {
  const { unit } = display(siUnit, dimension)
  return unit ? `${label} (${unit})` : label
}

export function toDisplay(
  value: number,
  siUnit: string | null | undefined,
  dimension?: string | null
): number {
  const { factor, offset } = display(siUnit, dimension)
  return value * factor + offset
}

/**
 * 표시 값 → SI. `toDisplay` 의 역이다.
 *
 * 오프셋이 생긴 뒤로는 **나누기만 해서는 안 된다.** 25 °C 를 25 K 로 보내면
 * -248 °C 다. 두 함수를 짝으로 두는 이유가 이것이다.
 */
export function fromDisplay(
  value: number,
  siUnit: string | null | undefined,
  dimension?: string | null
): number {
  const { factor, offset } = display(siUnit, dimension)
  return (value - offset) / factor
}

/**
 * 숫자 칸 가운데 **숫자로 못 읽는 칸의 이름** — 비운 칸은 「안 적음」 이라 넣지 않는다.
 *
 * 숫자 칸은 글자 칸(`inputMode="decimal"`)이라 「0,3」 · 「1.2mm」 를 칠 수 있다. 그대로
 * `Number()` 를 거치면 `NaN` 이 되고, `JSON.stringify` 가 그것을 `null` 로 보내 **서버의 값이
 * 지워진 채 「저장했다」 로 닫혔다**(2026-11-28 전반 점검: 밀도 · 푸아송비 · 두께 · 시편 치수).
 * 저장하기 전에 이것으로 막는다. 「0,3」 을 0.3 으로 짐작하지 않는다 — 「1,000」 과 갈리지 않는다.
 */
export function unreadableNumbers(fields: [label: string, text: string][]): string[] {
  return fields
    .filter(([, text]) => text.trim() !== '' && !Number.isFinite(Number(text.trim())))
    .map(([label]) => label)
}

/** `unreadableNumbers` 가 찾은 칸을 사람에게 — 무엇을 고치면 되는지까지. */
export function unreadableMessage(labels: string[]): string {
  return `숫자로 읽지 못한 칸이 있어 저장하지 않았습니다: ${labels.join(' · ')}. 소수점은 「.」 으로 적고 단위는 빼 주세요(예: 0.3).`
}

/**
 * SI 값을 **편집 상자에 넣을 표시 문자열로.** 비었으면 빈 문자열.
 *
 * `7850 × 1e-12` 는 `7.8500000000000005e-9` 처럼 부동소수 꼬리를 단다. 그대로 상자에 넣으면
 * 사람은 없는 자릿수를 보고, 고치지 않고 저장해도 값이 미세하게 바뀐다 — 10자리로 자른다
 * (`EditSpecimenDialog` 와 같은 규칙). 읽는 자리의 `significant`(4자리)보다 넉넉한 까닭은
 * 사람이 적은 자릿수를 상자가 지우면 안 되어서다.
 */
export function editableText(
  value: number | null | undefined,
  siUnit: string | null | undefined,
  dimension?: string | null
): string {
  if (value == null) return ''
  return String(Number(toDisplay(value, siUnit, dimension).toPrecision(10)))
}

/**
 * **차이(Δ)는 오프셋을 빼지 않는다.**
 *
 * 온도 차 10 K 는 10 °C 이지 -263 °C 가 아니다. 65도 같은 것을 갖고 있었다
 * (`quantity_semantics == "temperature.difference"` 면 오프셋을 건너뛴다).
 * 지금은 차이를 표시하는 자리가 없지만, 생기는 순간 이 함수를 써야 한다 —
 * 안 쓰면 273.15 만큼 어긋난 값이 그럴듯하게 나온다.
 */
export function spanToDisplay(
  value: number,
  siUnit: string | null | undefined,
  dimension?: string | null
): number {
  return value * display(siUnit, dimension).factor
}

/** 요약값 한 줄을 사람이 읽는 문자열로. */
export function formatValue(
  value: number | null,
  text: string | null,
  siUnit: string | null,
  dimension?: string | null
): string {
  if (value === null) return text ?? '—'
  const { unit, factor, offset } = display(siUnit, dimension)
  const shown = value * factor + offset
  const magnitude = Math.abs(shown)
  const rounded =
    magnitude === 0
      ? '0'
      : magnitude >= 10000 || magnitude < 0.001
        ? shown.toExponential(3)
        : significant(shown).toString()
  return unit ? `${rounded} ${unit}` : rounded
}

/**
 * 조건 입력이 **화면에서 어떤 단위로 받아지는지**. 업로드할 때 값과 함께 보낸다.
 *
 * 이것을 안 보내던 때 실제로 사고가 났다: 라벨은 `탄성역 속도 (mm/min)` 인데 값은
 * 그대로 보내서, 서버가 정의의 `si_unit`(m/s)으로 해석해 **6만 배** 어긋난 값을
 * 저장했다. 숫자가 그럴듯해 보여 화면 어디에도 티가 나지 않는다.
 *
 * 변환은 여전히 서버가 한다 — 화면은 "내가 받은 단위는 이것" 이라고 말할 뿐이다.
 */
export function conditionUnits(
  fields: { key: string; si_unit?: string | null; dimension?: string | null }[]
) {
  const map: Record<string, string> = {}
  for (const field of fields) {
    if (!field.si_unit) continue
    const { unit } = display(field.si_unit, field.dimension)
    if (unit) map[field.key] = unit
  }
  return map
}

/**
 * 편집 화면이 고르게 할 차원과 단위. **서버의 `matcore/units` 표를 좁혀 옮긴 것**
 * 이므로 거기에 없는 단위를 넣으면 저장할 때 거절당한다.
 *
 * 완전한 복제가 아니라 자주 쓰는 것만 둔다 — 목록이 길면 고르기 어렵고, 서버가
 * 최종 판정을 하므로 화면이 전부 알 필요는 없다.
 */
/**
 * 차원별 **저장 단위**. 고르는 것이 아니라 정해져 있다.
 *
 * 값은 언제나 그 차원의 정본 SI 로 저장된다. 정의에 `MPa` 라고 적으면 저장된
 * 숫자는 Pa 인데 화면은 MPa 로 읽어 10⁶ 배 틀린다 — 서버도 이것을 거절한다.
 */
export const SI_BY_DIMENSION: Record<string, string> = {
  length: 'm',
  area: 'm2',
  force: 'N',
  stress: 'Pa',
  strain: '1',
  strain_rate: '1/s',
  velocity: 'm/s',
  time: 's',
  temperature: 'K',
  frequency: 'Hz',
  angular_frequency: 'rad/s',
  inverse_temperature: '1/K',
  // **해석용 열물성.** 시험이 안 주고 문헌·규격에서 온다 — 선언 물성으로
  // 들어온다(ADR 0016). 차원이 여기 있어야 화면이 단위 칸을 그릴 수 있다.
  specific_heat: 'J/(kg.K)',
  thermal_conductivity: 'W/(m.K)',
  compliance: '1/Pa',
  mass: 'kg',
  density: 'kg/m3',
  angle: 'rad',
  dimensionless: '1',
  // 문헌 카탈로그의 SI 조합 단위 — 서버 `SI_UNITS` 와 키가 같아야 한다(아키텍처 시험).
  line_force: 'N/m',
  energy_per_area: 'J/m2',
  resistivity: 'ohm.m',
  resistance: 'ohm',
  electric_conductivity: 'S/m',
  viscosity: 'Pa.s',
  photon_energy: 'eV',
  gas_permeability: 'mol/(m.s.Pa)',
  molar_energy: 'J/mol',
  diffusivity: 'm2/s',
  fracture_toughness: 'Pa.m0.5',
  electric_field: 'V/m',
  magnetic_field: 'A/m',
  mass_flux: 'kg/(m2.s)',
  magnetic_flux_density: 'T',
  specific_area: 'm2/kg',
  voltage: 'V',
  energy: 'J',
  molar_mass: 'kg/mol',
  energy_density: 'J/m3',
  thermal_resistance: 'K.m2/W',
  specific_volume: 'm3/kg',
  acoustic_impedance: 'Pa.s/m',
  energy_per_length: 'J/m',
  decibel: 'dB',
  concentration: 'mol/m3',
  charge_per_force: 'C/N',
  specific_energy: 'J/kg',
  crack_growth_rate: 'm/cycle',
  molar_absorptivity: 'm2/mol',
  gas_solubility: 'mol/(m3.Pa)',
  volumetric_flux: 'm3/(m2.s)',
  melt_flow_rate: 'g/600s',
  mass_permeability: 'kg/(m.s)',
  carrier_mobility: 'm2/(V.s)',
  gas_permeance: 'mol/(m2.s.Pa)',
  specific_wear_rate: 'm3/(N.m)',
  number_density: '1/m3',
  areal_density: 'kg/m2',
  gas_permeance_volumetric: 'm3/(m2.s.Pa)',
  molar_volume: 'm3/mol',
  hall_coefficient: 'm3/C',
  rate_constant: 'm3/(mol.s)',
  heat_flux: 'W/m2',
}

export const UNITS_BY_DIMENSION: Record<string, string[]> = {
  length: ['m', 'mm', 'cm', 'um'],
  area: ['m2', 'mm2', 'cm2'],
  force: ['N', 'kN'],
  stress: ['Pa', 'kPa', 'MPa', 'GPa'],
  strain: ['1', '%'],
  strain_rate: ['1/s', '1/min'],
  velocity: ['m/s', 'mm/s', 'mm/min'],
  time: ['s', 'ms', 'min', 'h'],
  temperature: ['K', 'degC'],
  frequency: ['Hz', 'kHz'],
  // DMA 가 각주파수를 준다. 이것이 빠져 있어서 화면에서 DMA 종류를 만들 수 없었다.
  angular_frequency: ['rad/s'],
  inverse_temperature: ['1/K'],
  // 실무 표기를 함께 받는다. `J/kgK` 는 규격서에서, `kJ/(kg.K)` 는 폴리머
  // 자료에서 흔하다.
  specific_heat: ['J/(kg.K)', 'J/kgK', 'kJ/(kg.K)'],
  thermal_conductivity: ['W/(m.K)', 'W/mK'],
  compliance: ['1/MPa', '1/Pa'],
  mass: ['kg', 'g', 'tonne'],
  density: ['tonne/mm3', 'kg/m3', 'g/cm3'],
  angle: ['rad', 'deg'],
  dimensionless: ['1'],
  // 문헌 카탈로그의 SI 조합 단위. 정본과, 그 분야가 실제로 쓰는 표기.
  line_force: ['N/m', 'mN/m'],
  energy_per_area: ['J/m2', 'mJ/m2'],
  resistivity: ['ohm.m', 'ohm.cm'],
  resistance: ['ohm'],
  electric_conductivity: ['S/m', 'S/cm'],
  viscosity: ['Pa.s', 'mPa.s', 'cP'],
  photon_energy: ['eV'],
  gas_permeability: ['mol/(m.s.Pa)'],
  molar_energy: ['J/mol', 'kJ/mol'],
  diffusivity: ['m2/s', 'mm2/s'],
  fracture_toughness: ['Pa.m0.5', 'MPa.m0.5'],
  electric_field: ['V/m', 'kV/mm'],
  magnetic_field: ['A/m'],
  mass_flux: ['kg/(m2.s)'],
  magnetic_flux_density: ['T', 'mT'],
  specific_area: ['m2/kg'],
  voltage: ['V'],
  energy: ['J', 'kJ'],
  molar_mass: ['kg/mol', 'g/mol'],
  energy_density: ['J/m3', 'kJ/m3'],
  thermal_resistance: ['K.m2/W'],
  specific_volume: ['m3/kg'],
  acoustic_impedance: ['Pa.s/m'],
  energy_per_length: ['J/m', 'kJ/m'],
  decibel: ['dB'],
  concentration: ['mol/m3'],
  charge_per_force: ['C/N', 'pC/N'],
  specific_energy: ['J/kg', 'kJ/kg'],
  crack_growth_rate: ['m/cycle'],
  molar_absorptivity: ['m2/mol'],
  gas_solubility: ['mol/(m3.Pa)'],
  volumetric_flux: ['m3/(m2.s)'],
  melt_flow_rate: ['g/600s', 'g/10min'],
  mass_permeability: ['kg/(m.s)'],
  carrier_mobility: ['m2/(V.s)'],
  gas_permeance: ['mol/(m2.s.Pa)'],
  specific_wear_rate: ['m3/(N.m)'],
  number_density: ['1/m3'],
  areal_density: ['kg/m2'],
  gas_permeance_volumetric: ['m3/(m2.s.Pa)'],
  molar_volume: ['m3/mol'],
  hall_coefficient: ['m3/C'],
  rate_constant: ['m3/(mol.s)'],
  heat_flux: ['W/m2'],
}

/**
 * 차원의 우리말 이름. **골라야 하는 자리에 `strain_rate` 라고 띄우지 않는다.**
 *
 * 표에 없으면 키를 그대로 보여 준다 — 서버에 차원이 늘어도 화면이 안 멈춘다.
 */
export const DIMENSION_LABELS: Record<string, string> = {
  length: '길이',
  area: '면적',
  force: '힘',
  stress: '응력',
  strain: '변형률',
  strain_rate: '변형률 속도',
  velocity: '속도',
  time: '시간',
  temperature: '온도',
  frequency: '주파수',
  angular_frequency: '각주파수',
  inverse_temperature: '온도 역수',
  specific_heat: '비열',
  thermal_conductivity: '열전도율',
  compliance: '컴플라이언스',
  mass: '질량',
  density: '밀도',
  angle: '각도',
  dimensionless: '무차원 (비율·개수)',
  line_force: '선하중 (박리·택)',
  energy_per_area: '단위면적당 에너지',
  resistivity: '체적저항률',
  resistance: '저항',
  electric_conductivity: '전기전도율',
  viscosity: '점도',
  photon_energy: '준위 에너지',
  gas_permeability: '기체 투과도',
  molar_energy: '몰당 에너지',
  diffusivity: '확산율',
  fracture_toughness: '파괴인성',
  electric_field: '전계 강도',
  magnetic_field: '자계 강도',
  mass_flux: '질량 플럭스',
  magnetic_flux_density: '자속밀도',
  specific_area: '비표면적',
  voltage: '전위',
  energy: '에너지',
  molar_mass: '몰질량',
  energy_density: '에너지 밀도',
  thermal_resistance: '열저항',
  specific_volume: '비체적',
  acoustic_impedance: '음향 임피던스',
  energy_per_length: '길이당 에너지',
  decibel: '데시벨',
  concentration: '농도',
  charge_per_force: '전하/힘 (압전상수)',
  specific_energy: '질량당 에너지',
  crack_growth_rate: '균열성장률',
  molar_absorptivity: '몰흡광계수',
  gas_solubility: '기체 용해도',
  volumetric_flux: '부피 플럭스',
  melt_flow_rate: '용융흐름지수',
  mass_permeability: '질량 투과율',
  carrier_mobility: '캐리어 이동도',
  gas_permeance: '기체 투과계수 (몰)',
  specific_wear_rate: '비마모율',
  number_density: '수밀도',
  areal_density: '단위면적당 질량',
  gas_permeance_volumetric: '기체 투과계수 (부피)',
  molar_volume: '몰부피',
  hall_coefficient: '홀 계수',
  rate_constant: '반응속도상수',
  heat_flux: '열유속',
}

/** 서버 `matcore.units.SI_UNITS` 의 차원과 같아야 한다. 어긋나면 정의 저장을
 *  서버가 거절하므로 **조용히 틀리지는 않는다** — 화면에서 바로 드러난다. */
export const DIMENSIONS = Object.keys(UNITS_BY_DIMENSION)

export const VALUE_TYPES = [
  { value: 'number', label: '숫자' },
  { value: 'text', label: '문자' },
  { value: 'choice', label: '선택' },
  { value: 'date', label: '날짜' },
  { value: 'boolean', label: '예/아니오' },
] as const


/**
 * 값 하나를 사람이 읽는 문자열로 — **자릿수까지 골라 준다.**
 *
 * `formatValue` 와 다른 점: 응력은 크기에 따라 MPa/GPa 를 오간다. 205000 MPa 로
 * 적힌 탄성계수는 아무도 안 읽는다.
 *
 * **이 함수가 없어서 같은 코드가 세 번 복제돼 있었다**(처리 패널·결과 목록·배치
 * 다이얼로그). 셋 다 `value / 1e6` 을 손으로 적었고, 셋 다 **Pa 만 알았다** —
 * 스칼라가 m 나 K 로 오면 SI 그대로 나왔다. 환산 규칙이 여러 곳에 있으면
 * 언젠가 갈라진다는 것이 이 파일의 첫 줄에 적혀 있다.
 */
/**
 * **표시 유효숫자.**
 *
 * 물성 실무의 관행은 3~4자리다 — ASTM E8 · ISO 6892 가 인장 결과를 유효숫자
 * 3자리로 보고하게 하고, 밀시트·성적서도 대개 3~4자리다.
 *
 * **자리를 더 적는 것은 없는 정밀도를 주장하는 것이다.** `77.748477312` 는 float
 * 계산이 낸 자릿수이지 그만큼 정확하다는 뜻이 아니고, 그 값을 본 사람은 측정이
 * 그만큼 정밀했다고 읽는다.
 *
 * 4로 둔 이유: 3이면 `206 GPa` 는 되지만 `7.85 g/cm³` 옆의 `1.234 mm` 같은 치수가
 * 굵어진다. 4는 실무 상한이면서 치수까지 덮는다.
 *
 * **저장 값은 여기서 자르지 않는다.** 사람이 적은 값은 적은 그대로 남아야 하고
 * (편집 상자), 계산도 SI 원값으로 한다 — 이 상수는 **읽는 자리에만** 쓴다.
 */
export const SIGNIFICANT_DIGITS = 4

/** 표시용으로 자른 수. 뒤따르는 0 은 떼어 낸다(`206.0` → `206`). */
export function significant(value: number): number {
  return Number(value.toPrecision(SIGNIFICANT_DIGITS))
}

/**
 * 선언 물성 점의 **조건을 읽는 글**로 — `1 GHz` · `589 nm` · `23 °C`. 표시 전용(저장은 SI).
 *
 * 유전율은 1 MHz 와 10 GHz 에서 값이 다르다(2026-10-01). 요약에 숫자만 서면 그것이 어느
 * 주파수의 값인지 모른다 — 접두어는 값이 1 이상이 되는 가장 큰 것을 고른다.
 */
export function formatCondition(point: {
  temperature_k?: number | null
  frequency_hz?: number | null
  wavelength_m?: number | null
}): string | null {
  if (point.frequency_hz != null) {
    const steps: [number, string][] = [
      [1e9, 'GHz'],
      [1e6, 'MHz'],
      [1e3, 'kHz'],
    ]
    for (const [factor, unit] of steps) {
      if (Math.abs(point.frequency_hz) >= factor) {
        return `${significant(point.frequency_hz / factor)} ${unit}`
      }
    }
    return `${significant(point.frequency_hz)} Hz`
  }
  if (point.wavelength_m != null) return `${significant(point.wavelength_m * 1e9)} nm`
  if (point.temperature_k != null) {
    const { unit } = display('K', 'temperature')
    return `${significant(toDisplay(point.temperature_k, 'K', 'temperature'))} ${unit}`
  }
  return null
}

export function formatScalar(
  value: number,
  siUnit: string | null | undefined,
  dimension?: string | null,
  /** 차이(폭)인 값 — 오프셋을 빼지 않는다. 표준편차 · WLF C2 가 이쪽이다(`formatSpan`). */
  span = false
): string {
  // 응력만 예외다. GPa 까지 올라가는 것은 탄성계수뿐이고, 그 값을 MPa 로 적으면
  // 205000 이 된다.
  if (siUnit === 'Pa' && Math.abs(value) >= 1e9) {
    return `${significant(value / 1e9)} GPa`
  }
  const { unit, factor, offset } = display(siUnit, dimension)
  const shown = value * factor + (span ? 0 : offset)
  const magnitude = Math.abs(shown)
  const text =
    magnitude === 0
      ? '0'
      : magnitude >= 100000 || magnitude < 0.001
        ? shown.toExponential(3)
        : String(significant(shown))
  return unit ? `${text} ${unit}` : text
}

/**
 * **차이(폭)를 사람이 읽는 글자로** — 표준편차 · 온도 폭(WLF C2).
 *
 * 실측(2026-11-15 전반 점검): 유리전이온도의 표준편차 2 K 가 「± -271.1」 로, WLF C2
 * 51.6 K 가 「-221.6 °C」 로 섰다 — 절대값용 서식이 오프셋(−273.15)을 뺐다.
 */
export function formatSpan(
  value: number,
  siUnit: string | null | undefined,
  dimension?: string | null
): string {
  return formatScalar(value, siUnit, dimension, true)
}
