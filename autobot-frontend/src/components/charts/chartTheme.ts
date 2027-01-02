// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0

/**
 * The options every chart starts from, in the colours of the active theme (Issue #704, #24014).
 *
 * All values are read from the design tokens. Read inside a `computed`, they follow a change of theme
 * (see `getCssVar`). The fallbacks are for SSR and tests.
 */
import { getCssVar } from '@/composables/useCssVars'

type Options = Record<string, unknown>

/** The share of full brightness below which a card counts as dark. */
const DARK_BELOW = 0.5

/** Whether the card a chart stands on is dark; ApexCharts asks for its own menus and tooltips. */
function isDark(): boolean {
  const hex = /^#([\da-f]{2})([\da-f]{2})([\da-f]{2})/i.exec(getCssVar('--bg-secondary', '#1e293b'))
  if (!hex) return false
  const [red, green, blue] = hex.slice(1).map((part) => parseInt(part, 16) / 255)
  return 0.2126 * red + 0.7152 * green + 0.0722 * blue < DARK_BELOW
}

/** The drawing area, its tools and its movement. */
function canvas(): Options {
  return {
    chart: {
      background: 'transparent',
      foreColor: getCssVar('--text-primary', '#e2e8f0'),
      fontFamily: getCssVar('--font-sans', 'Inter, system-ui, sans-serif'),
      toolbar: {
        show: true,
        tools: {
          download: true,
          selection: true,
          zoom: true,
          zoomin: true,
          zoomout: true,
          pan: true,
          reset: true
        },
        autoSelected: 'zoom'
      },
      // #15749: no `enabled` here. Whether a chart animates is decided per
      // render in `mergedOptions`, where the user's motion preference is known.
      animations: {
        easing: 'easeinout',
        speed: 400,
        animateGradually: {
          enabled: true,
          delay: 50
        },
        dynamicAnimation: {
          enabled: true,
          speed: 300
        }
      },
      dropShadow: {
        enabled: false
      }
    }
  }
}

/** The colours of the series, and how lines, fills and pointed-at shapes are drawn. */
function paint(): Options {
  return {
    theme: {
      mode: isDark() ? 'dark' : 'light',
      palette: 'palette1'
    },
    // Chart colors from design tokens (Issue #704)
    colors: [
      getCssVar('--chart-blue', '#3b82f6'),
      getCssVar('--chart-green', '#22c55e'),
      getCssVar('--chart-yellow', '#f59e0b'),
      getCssVar('--chart-red', '#ef4444'),
      getCssVar('--chart-purple', '#8b5cf6'),
      getCssVar('--chart-cyan', '#06b6d4'),
      getCssVar('--chart-pink', '#ec4899'),
      getCssVar('--chart-orange', '#f97316'),
      getCssVar('--chart-teal', '#14b8a6'),
      getCssVar('--chart-indigo', '#6366f1')
    ],
    stroke: {
      show: true,
      curve: 'smooth',
      lineCap: 'round',
      width: 2
    },
    fill: {
      type: 'solid',
      opacity: 0.85
    },
    states: {
      hover: {
        filter: {
          type: 'lighten',
          value: 0.1
        }
      },
      active: {
        filter: {
          type: 'darken',
          value: 0.1
        }
      }
    },
    responsive: [
      {
        breakpoint: 768,
        options: {
          chart: {
            toolbar: {
              show: false
            }
          },
          legend: {
            position: 'bottom',
            offsetY: 0
          }
        }
      }
    ],
  }
}

/** The lines and words around the drawing. */
function axes(): Options {
  return {
    grid: {
      show: true,
      borderColor: getCssVar('--bg-tertiary', '#334155'),
      strokeDashArray: 3,
      position: 'back',
      xaxis: {
        lines: {
          show: false
        }
      },
      yaxis: {
        lines: {
          show: true
        }
      },
      padding: {
        top: 10,
        right: 10,
        bottom: 0,
        left: 10
      }
    },
    xaxis: {
      labels: {
        style: {
          colors: getCssVar('--text-secondary', '#94a3b8'),
          fontSize: '12px'
        }
      },
      axisBorder: {
        show: true,
        color: getCssVar('--border-default', '#475569')
      },
      axisTicks: {
        show: true,
        color: getCssVar('--border-default', '#475569')
      }
    },
    yaxis: {
      labels: {
        style: {
          colors: getCssVar('--text-secondary', '#94a3b8'),
          fontSize: '12px'
        }
      }
    },
  }
}

/** What is written on the drawing or beside it. */
function words(): Options {
  return {
    tooltip: {
      enabled: true,
      theme: isDark() ? 'dark' : 'light',
      style: {
        fontSize: '12px',
        fontFamily: getCssVar('--font-sans', 'Inter, system-ui, sans-serif')
      },
      x: {
        show: true
      },
      y: {
        formatter: (value: number) => {
          if (typeof value === 'number') {
            return value.toLocaleString()
          }
          return String(value)
        }
      }
    },
    legend: {
      show: true,
      position: 'bottom',
      horizontalAlign: 'center',
      fontSize: '12px',
      fontFamily: getCssVar('--font-sans', 'Inter, system-ui, sans-serif'),
      fontWeight: 400,
      labels: {
        colors: getCssVar('--text-primary', '#e2e8f0')
      },
      markers: {
        width: 12,
        height: 12,
        radius: 2
      },
      itemMargin: {
        horizontal: 10,
        vertical: 5
      }
    },
    dataLabels: {
      enabled: false,
      style: {
        fontSize: '11px',
        fontFamily: getCssVar('--font-sans', 'Inter, system-ui, sans-serif'),
        fontWeight: 500,
        // with a background, this is the colour of the box and `foreColor` that of the words (#24014)
        colors: [getCssVar('--bg-secondary', '#1e293b')]
      },
      background: {
        enabled: true,
        foreColor: getCssVar('--text-primary', '#e2e8f0'),
        borderRadius: 2,
        padding: 4,
        opacity: 0.9,
        borderWidth: 0
      },
      dropShadow: { enabled: false }
    },
  }
}

/** The shapes of charts that say a value with a colour or an angle. */
function gauges(): Options {
  return {
    radialBar: {
      hollow: {
        size: '60%'
      },
      track: {
        background: getCssVar('--bg-tertiary', '#334155')
      },
      dataLabels: {
        name: {
          fontSize: '14px',
          color: getCssVar('--text-primary', '#e2e8f0')
        },
        value: {
          fontSize: '24px',
          color: getCssVar('--text-primary', '#e2e8f0')
        }
      }
    },
    treemap: {
      enableShades: true,
      shadeIntensity: 0.5,
      distributed: false,
      useFillColorAsStroke: false
    },
    heatmap: {
      radius: 2,
      enableShades: true,
      shadeIntensity: 0.5,
      colorScale: {
        ranges: [
          { from: 0, to: 25, color: getCssVar('--color-info-dark', '#1d4ed8'), name: 'low' },
          { from: 26, to: 50, color: getCssVar('--chart-blue', '#3b82f6'), name: 'medium' },
          { from: 51, to: 75, color: getCssVar('--chart-yellow', '#f59e0b'), name: 'high' },
          { from: 76, to: 100, color: getCssVar('--chart-red', '#ef4444'), name: 'critical' }
        ]
      }
    }
  }
}

/** The shapes of each kind of chart; *totalLabel* stands in the middle of a donut. */
function shapes(totalLabel: string): Options {
  return {
    plotOptions: {
      bar: {
        horizontal: false,
        borderRadius: 4,
        columnWidth: '60%',
        dataLabels: {
          position: 'top'
        }
      },
      pie: {
        donut: {
          size: '55%',
          labels: {
            show: true,
            name: {
              show: true,
              fontSize: '14px',
              fontFamily: getCssVar('--font-sans', 'Inter, system-ui, sans-serif'),
              color: getCssVar('--text-primary', '#e2e8f0')
            },
            value: {
              show: true,
              fontSize: '22px',
              fontFamily: getCssVar('--font-sans', 'Inter, system-ui, sans-serif'),
              color: getCssVar('--text-primary', '#e2e8f0'),
              formatter: (val: string) => val
            },
            total: {
              show: true,
              showAlways: false,
              label: totalLabel,
              fontSize: '14px',
              fontFamily: getCssVar('--font-sans', 'Inter, system-ui, sans-serif'),
              color: getCssVar('--text-secondary', '#94a3b8')
            }
          }
        }
      },
      ...gauges()
    }
  }
}

/** The options of the active theme; *totalLabel* stands in the middle of a donut. */
export function chartTheme(totalLabel: string): Options {
  return { ...canvas(), ...paint(), ...axes(), ...words(), ...shapes(totalLabel) }
}
