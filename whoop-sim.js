/* Motor matemático de recuperación y sueño. JavaScript puro, sin módulos ni dependencias. */
(function (global) {
  'use strict';

  const DEFAULTS = {
    baselineDays: 30,
    alpha: 2 / 31,
    minSigma: 1e-6,

    recoveryWeights: {
      hrv: 0.50,
      rhr: 0.25,
      rr: 0.10,
      sleep: 0.15
    },

    recoveryBias: 0.45,

    recoveryThresholds: {
      optimal: 50,
      moderate: 34,
      rhrMax: 52
    },

    sleepBaseMin: 465,
    strainKappa: 3.5,
    sleepDebtCapMin: 90,
    sleepDebtFactor: 0.25,
    sleepDebtDecay: 0.5,

    sleepWeights: {
      hours: 0.75,
      efficiency: 0.15,
      consistency: 0.10,
      stress: 0.10
    },

    sleepWeightsWithStress: {
      hours: 0.70,
      efficiency: 0.10,
      consistency: 0.10,
      stress: 0.10
    },

    efficiencyTarget: 0.85,
    consistencyWindow: 5,

    strainCurve: {
      scale: 40,
      loadAt14: 100,
      max: 20,
      logBase: 1.5
    }
  };

  const clone = x => JSON.parse(JSON.stringify(x));

  const finite = x =>
    x !== null &&
    x !== '' &&
    Number.isFinite(Number(x));

  const num = (x, fallback = null) =>
    finite(x) ? Number(x) : fallback;

  const clamp = (x, a, b) =>
    Math.max(a, Math.min(b, x));

  const dateKey = x =>
    String(x || '').slice(0, 10);

  // Convierte horarios o timestamps a minutos desde medianoche.
  const parseClock = x => {
    if (!finite(x) && (typeof x !== 'string' || !x.trim())) {
      return null;
    }

    if (
      typeof x === 'number' ||
      (typeof x === 'string' && /^\d+(?:\.\d+)?$/.test(x))
    ) {
      let n = Number(x);

      if (n > 1e11) n /= 1000;

      return n >= 0 && n <= 1440
        ? n
        : ((n % 86400) / 60 + 1440) % 1440;
    }

    const s = String(x);
    const m = s.match(/(?:T|\s)?(\d{1,2}):(\d{2})/);

    if (m) {
      return Number(m[1]) * 60 + Number(m[2]);
    }

    const d = Date.parse(s);

    return Number.isFinite(d)
      ? new Date(d).getHours() * 60 + new Date(d).getMinutes()
      : null;
  };

  // Función de distribución acumulada normal estándar.
  function normalCdf(x) {
    // Aproximación de Abramowitz-Stegun 7.1.26.
    const sign = x < 0 ? -1 : 1;
    const z = Math.abs(x) / Math.sqrt(2);
    const t = 1 / (1 + 0.3275911 * z);

    const erf =
      1 -
      (((((1.061405429 * t - 1.453152027) * t) +
        1.421413741) * t -
        0.284496736) * t +
        0.254829592) *
      t *
      Math.exp(-z * z);

    return 0.5 * (1 + sign * erf);
  }

  // Calcula z-scores mediante una línea base EWMA.
  function ewmaZ(values, transform) {
    let mu = null;
    let variance = 0;

    return values.map(value => {
      const x0 = num(value);
      const x = x0 == null ? null : transform(x0);

      if (x == null || !Number.isFinite(x)) {
        return null;
      }

      const z =
        mu == null
          ? 0
          : (x - mu) /
            Math.sqrt(Math.max(variance, CONFIG.minSigma));

      if (mu == null) {
        mu = x;
        variance = 1;
      } else {
        const delta = x - mu;

        variance =
          (1 - CONFIG.alpha) *
          (variance + CONFIG.alpha * delta * delta);

        mu =
          (1 - CONFIG.alpha) * mu +
          CONFIG.alpha * x;
      }

      return clamp(z, -3, 3);
    });
  }

  let CONFIG = clone(DEFAULTS);

  // Combina la configuración personalizada con los valores por defecto.
  function mergeConfig(input) {
    const out = clone(DEFAULTS);
    const src =
      input && typeof input === 'object'
        ? input
        : {};

    Object.keys(out).forEach(k => {
      if (
        typeof out[k] === 'number' &&
        Number.isFinite(Number(src[k]))
      ) {
        out[k] = Number(src[k]);
      }
    });

    [
      'recoveryWeights',
      'recoveryThresholds',
      'sleepWeights',
      'sleepWeightsWithStress',
      'strainCurve'
    ].forEach(k => {
      if (src[k] && typeof src[k] === 'object') {
        Object.keys(out[k]).forEach(j => {
          if (Number.isFinite(Number(src[k][j]))) {
            out[k][j] = Number(src[k][j]);
          }
        });
      }
    });

    out.alpha = clamp(out.alpha, 0.001, 0.5);
    out.sleepBaseMin = clamp(out.sleepBaseMin, 300, 720);
    out.recoveryThresholds.optimal = clamp(out.recoveryThresholds.optimal, 1, 99);
    out.recoveryThresholds.moderate = clamp(out.recoveryThresholds.moderate, 0, out.recoveryThresholds.optimal - 1);

    return out;
  }

  function setConfig(next) {
    CONFIG = mergeConfig(next);
    return getConfig();
  }

  function getConfig() {
    return clone(CONFIG);
  }

  // Clasifica el porcentaje de recuperación según los umbrales calibrados:
  // Verde (>= 50%): Óptimo / Entrenar normal
  // Ámbar (34% - 49% o pulso en reposo > 52 bpm dos días seguidos): Moderado / Vigilar sensaciones / Adaptar
  // Rojo (< 34%): Bajo / Recuperar
  function classifyRecovery(score, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const thr = CONFIG.recoveryThresholds || DEFAULTS.recoveryThresholds;
    const greenMin = Number.isFinite(Number(thr.optimal)) ? Number(thr.optimal) : 50;
    const amberMin = Number.isFinite(Number(thr.moderate)) ? Number(thr.moderate) : 34;
    const rhrTwoDaysHigh = Boolean(opts.rhrTwoDaysHigh);

    if (!finite(score)) {
      return {
        zone: 'unknown',
        label: 'Sin datos',
        status: 'Sin datos suficientes',
        advice: 'Sin datos',
        color: '#9aa3b8'
      };
    }

    const v = Number(score);

    if (v < amberMin) {
      return {
        zone: 'red',
        label: 'Baja',
        status: 'Bajo · Recuperar',
        advice: 'Recuperar',
        color: '#FF453A'
      };
    }

    if (v < greenMin || rhrTwoDaysHigh) {
      return {
        zone: 'amber',
        label: 'Moderada',
        status: rhrTwoDaysHigh && v >= greenMin
          ? 'Adaptar · Pulso >52 bpm (2 d)'
          : 'Moderado · Vigilar sensaciones',
        advice: 'Adaptar',
        color: '#FF9F0A'
      };
    }

    return {
      zone: 'green',
      label: 'Óptima',
      status: 'Óptimo · Entrenar normal',
      advice: 'Entrenar normal',
      color: '#30D158'
    };
  }

  // Recupera la configuración guardada en el navegador.
  function loadConfig() {
    try {
      const raw =
        global.localStorage &&
        global.localStorage.getItem('whoopSimConfig');

      if (raw) {
        const saved = JSON.parse(raw);

        // Migra el sesgo por defecto anterior; conserva cualquier valor
        // personalizado distinto de 0.25 que el usuario haya configurado.
        if (saved && Number(saved.recoveryBias) === 0.25) {
          saved.recoveryBias = DEFAULTS.recoveryBias;
        }

        // Migra los umbrales antiguos (67 / 34) a los nuevos umbrales calibrados (50 / 34).
        if (
          saved &&
          saved.recoveryThresholds &&
          Number(saved.recoveryThresholds.optimal) === 67
        ) {
          saved.recoveryThresholds.optimal = DEFAULTS.recoveryThresholds.optimal;
        }

        setConfig(saved);
      }
    } catch (_) {}

    return getConfig();
  }

  // Guarda la configuración actual.
  function saveConfig() {
    try {
      if (global.localStorage) {
        global.localStorage.setItem(
          'whoopSimConfig',
          JSON.stringify(CONFIG)
        );
      }

      return true;
    } catch (_) {
      return false;
    }
  }

  // Restablece los valores iniciales.
  function resetConfig() {
    CONFIG = clone(DEFAULTS);

    try {
      if (global.localStorage) {
        global.localStorage.removeItem('whoopSimConfig');
      }
    } catch (_) {}

    return getConfig();
  }

  // Obtiene el primer campo disponible entre varios alias.
  function getField(row, keys) {
    for (const k of keys) {
      if (row && row[k] != null && row[k] !== '') {
        return row[k];
      }
    }

    return null;
  }

  // Convierte carga diaria a una escala de Strain.
  function strainFromLoad(load) {
    if (!finite(load) || Number(load) <= 0) {
      return 0;
    }

    const c = CONFIG.strainCurve;
    const scale = Math.max(0.01, c.scale);

    const denominator = Math.log1p(c.loadAt14 / scale);

    return clamp(
      c.max *
      Math.log1p(Math.max(0, Number(load)) / scale) /
      (Math.log1p(200 / scale) || denominator),
      0,
      c.max
    );
  }

  // Desviación típica circular para horarios de sueño.
  function circularStd(values) {
    const a = values
      .filter(finite)
      .map(x => Number(x) * 2 * Math.PI / 1440);

    if (a.length < 2) {
      return null;
    }

    const s =
      a.reduce((v, x) => v + Math.sin(x), 0) / a.length;

    const c =
      a.reduce((v, x) => v + Math.cos(x), 0) / a.length;

    return (
      Math.sqrt(
        Math.max(
          0,
          -2 * Math.log(
            Math.max(1e-12, Math.sqrt(s * s + c * c))
          )
        )
      ) *
      1440 /
      (2 * Math.PI)
    );
  }

  // MOTOR PRINCIPAL
  function compute(wellness, activities) {

    // Validación y ordenación del histórico de bienestar.
    const W = (
      Array.isArray(wellness) ? wellness : []
    )
      .filter(x => x && typeof x === 'object')
      .slice()
      .sort((a, b) =>
        dateKey(a.f || a.date).localeCompare(
          dateKey(b.f || b.date)
        )
      );

    const A = Array.isArray(activities)
      ? activities
      : [];

    // Acumulamos la carga de las actividades por día.
    const loads = {};

    A.forEach(a => {
      if (!a) return;

      const d = dateKey(a.f || a.date);

      const v = num(
        a.tl ?? a.load ?? a.icu_training_load,
        0
      );

      if (d) {
        loads[d] =
          (loads[d] || 0) + Math.max(0, v || 0);
      }
    });

    // Normalizamos los datos de intervals.icu.
    const rows = W.map(w => {
      const date = dateKey(w.f || w.date);

      const tstSec = num(
        getField(w, [
          'sleepSecs',
          'SleepSecs',
          'sleepDurationSecs'
        ]),
        num(w.sue) != null
          ? Number(w.sue) * 3600
          : null
      );

      const awake = num(
        getField(w, [
          'awakeSecs',
          'AwakeTime',
          'awakeTimeSecs',
          'AwakeSecs'
        ])
      );

      let tibSec = num(
        getField(w, [
          'timeInBedSecs',
          'TimeInBedSecs',
          'timeInBed'
        ])
      );

      if (
        tibSec == null &&
        tstSec != null &&
        awake != null
      ) {
        tibSec = tstSec + awake;
      }

      const start = parseClock(
        getField(w, [
          'sleepStart',
          'sleep_start',
          'SleepStart',
          'sleepStartTime',
          'bedtime',
          'sleepStartLocal'
        ])
      );

      const end = parseClock(
        getField(w, [
          'sleepEnd',
          'sleep_end',
          'SleepEnd',
          'sleepEndTime',
          'wakeTime',
          'sleepEndLocal'
        ])
      );

      const load = loads[date] || 0;

      return {
        date,
        hrv: num(w.hrv),
        rhr: num(w.rhr ?? w.restingHR),
        rr: num(
          w.rr ??
          w.respiration ??
          w.respiratoryRate
        ),
        tst: tstSec == null ? null : tstSec / 60,
        tib: tibSec == null ? null : tibSec / 60,
        bedtime: start,
        waketime: end,
        strain: strainFromLoad(load),
        load,
        nap: num(w.nap, 0) || 0,
        stress: num(w.stress),
        raw: w
      };
    });

    // Z-scores de las variables fisiológicas.
    const hrvZ = ewmaZ(
      rows.map(r => r.hrv),
      x => Math.log(Math.max(x, 1e-9))
    );

    const rhrZ = ewmaZ(
      rows.map(r => r.rhr),
      x => x
    ).map(x => x == null ? null : -x);

    const rrZ = ewmaZ(
      rows.map(r => r.rr),
      x => x
    ).map(x => x == null ? null : -x);

    const outputs = [];

    let debts = [];
    const numerators = [];

    let sleepMu = null;
    let sleepVariance = 1;

    rows.forEach((r, i) => {

      // Necesidad de sueño.
      const needExtra =
        CONFIG.strainKappa *
        Math.max(0, r.strain - 5);

      // Deuda de sueño ponderada de los últimos cuatro días.
      const debtRaw = debts
        .slice(-4)
        .reverse()
        .reduce(
          (s, d, k) =>
            s +
            Math.pow(CONFIG.sleepDebtDecay, k) *
            Math.max(0, d),
          0
        ) * CONFIG.sleepDebtFactor;

      const debt = Math.min(
        CONFIG.sleepDebtCapMin,
        debtRaw
      );

      const need =
        CONFIG.sleepBaseMin +
        needExtra +
        debt -
        r.nap;

      // Componentes de la puntuación del sueño.
      const H =
        r.tst == null || need <= 0
          ? null
          : Math.min(1, r.tst / need);

      const E =
        r.tst == null ||
        r.tib == null ||
        r.tib <= 0
          ? null
          : Math.min(
              1,
              (r.tst / r.tib) /
              CONFIG.efficiencyTarget
            );

      // Consistencia circadiana.
      const recent = rows.slice(
        Math.max(0, i - CONFIG.consistencyWindow + 1),
        i + 1
      );

      const circBed = circularStd(
        recent.map(x => x.bedtime)
      );

      const circWake = circularStd(
        recent.map(x => x.waketime)
      );

      const circValues = [
        circBed,
        circWake
      ].filter(finite);

      const circ = circValues.length
        ? circValues.reduce((a, b) => a + b, 0) /
          circValues.length
        : null;

      const C =
        circ == null
          ? null
          : 1 - Math.min(1, circ / 120);

      // Si existe estrés, usamos la ponderación correspondiente.
      const sleepWeights =
        r.stress != null
          ? CONFIG.sleepWeightsWithStress
          : CONFIG.sleepWeights;

      const parts = [
        ['hours', H, sleepWeights.hours],
        ['efficiency', E, sleepWeights.efficiency],
        ['consistency', C, sleepWeights.consistency]
      ];

      if (r.stress != null) {
        parts.push([
          'stress',
          1 - clamp(r.stress, 0, 1),
          sleepWeights.stress
        ]);
      }

      // Renormalización automática cuando faltan datos.
      const available = parts.filter(
        p => p[1] != null
      );

      const weightSum = available.reduce(
        (s, p) => s + p[2],
        0
      );

      const sleep =
        weightSum > 0
          ? 100 *
            available.reduce(
              (s, p) => s + p[1] * p[2],
              0
            ) /
            weightSum
          : null;

      // Componente de sueño utilizado en recuperación.
      const sleepPerf = H == null ? null : H;

      let sleepZCurrent = null;

      if (sleepPerf != null) {
        sleepZCurrent =
          sleepMu == null
            ? 0
            : clamp(
                (sleepPerf - sleepMu) /
                Math.sqrt(
                  Math.max(
                    sleepVariance,
                    CONFIG.minSigma
                  )
                ),
                -3,
                3
              );

        if (sleepMu == null) {
          sleepMu = sleepPerf;
          sleepVariance = 1;
        } else {
          const delta = sleepPerf - sleepMu;

          sleepVariance =
            (1 - CONFIG.alpha) *
            (
              sleepVariance +
              CONFIG.alpha * delta * delta
            );

          sleepMu =
            (1 - CONFIG.alpha) * sleepMu +
            CONFIG.alpha * sleepPerf;
        }
      }

      // Z-scores disponibles para recuperación.
      const zparts = {
        hrv: hrvZ[i],
        rhr: rhrZ[i],
        rr: rrZ[i],
        sleep: sleepZCurrent
      };

      const weighted = Object.entries(zparts)
        .reduce(
          (s, [k, z]) =>
            s +
            (z == null
              ? 0
              : z * CONFIG.recoveryWeights[k]),
          0
        );

      const activeWeight = Object.entries(zparts)
        .reduce(
          (s, [k, z]) =>
            s +
            (z == null
              ? 0
              : CONFIG.recoveryWeights[k]),
          0
        );

      const numerator =
        activeWeight > 0
          ? weighted *
            Object.values(CONFIG.recoveryWeights)
              .reduce((a, b) => a + b, 0) /
            activeWeight
          : null;

      if (numerator != null) {
        numerators.push(numerator);
      }

      // Escala de normalización de los últimos 60 días.
      const scaleVals = numerators.slice(-60);

      const avg = scaleVals.length
        ? scaleVals.reduce((a, b) => a + b, 0) /
          scaleVals.length
        : 0;

      const scale = scaleVals.length > 1
        ? Math.sqrt(
            scaleVals.reduce(
              (s, x) => s + (x - avg) ** 2,
              0
            ) / scaleVals.length
          )
        : 1;

      // Puntuación final de recuperación.
      const recovery =
        numerator == null
          ? null
          : 100 *
            normalCdf(
              numerator /
              Math.max(scale, 1) +
              CONFIG.recoveryBias
            );

      const recoveryClamped =
        recovery == null
          ? null
          : clamp(recovery, 0, 100);

      const rhrMax = Number((CONFIG.recoveryThresholds || DEFAULTS.recoveryThresholds).rhrMax) || 52;
      const rhrTwoDaysHigh = Boolean(
        i > 0 &&
        finite(r.rhr) &&
        finite(rows[i - 1].rhr) &&
        Number(r.rhr) > rhrMax &&
        Number(rows[i - 1].rhr) > rhrMax
      );

      const recoveryClass = classifyRecovery(recoveryClamped, { rhrTwoDaysHigh });

      // Resultado diario.
      const output = {
        date: r.date,

        recovery: recoveryClamped,
        recoveryZone: recoveryClass.zone,
        recoveryStatus: recoveryClass.status,
        recoveryAdvice: recoveryClass.advice,
        recoveryColor: recoveryClass.color,
        rhrTwoDaysHigh,

        sleep:
          sleep == null
            ? null
            : clamp(sleep, 0, 100),

        strain: r.strain,
        load: r.load,

        need: {
          base: CONFIG.sleepBaseMin,
          training: needExtra,
          debt,
          nap: r.nap,
          total: need
        },

        components: {
          H,
          E,
          C
        },

        z: {
          hrv: hrvZ[i],
          rhr: rhrZ[i],
          rr: rrZ[i],
          sleep: sleepZCurrent
        },

        sleepData: {
          tst: r.tst,
          tib: r.tib,
          bedtime: r.bedtime,
          waketime: r.waketime,
          stress: r.stress
        },

        contributions: Object.fromEntries(
          Object.entries(zparts).map(
            ([k, z]) => [
              k,
              z == null
                ? null
                : z * CONFIG.recoveryWeights[k]
            ]
          )
        )
      };

      outputs.push(output);

      // Actualizamos la deuda para el siguiente día.
      debts.push(
        r.tst == null
          ? 0
          : Math.max(0, need - r.tst)
      );
    });

    return outputs;
  }

  // API pública global: window.WhoopSim
  global.WhoopSim = {
    DEFAULTS: clone(DEFAULTS),
    getConfig,
    setConfig,
    loadConfig,
    saveConfig,
    resetConfig,
    classifyRecovery,
    compute,
    strainFromLoad,
    normalCdf
  };

  // CONFIG permite consultar y modificar la configuración.
  Object.defineProperty(global.WhoopSim, 'CONFIG', {
    enumerable: true,

    get: () => CONFIG,

    set: v => {
      setConfig(v);
    }
  });

  // Cargamos automáticamente la configuración guardada.
  loadConfig();

})(window);
