import io

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

from bot.utils.validators import format_amount


def create_pie_chart(data: list[tuple[str, float]]) -> io.BytesIO | None:
    """
    Создает современную кольцевую диаграмму (Donut chart) трат по категориям.
    - Сектора разделены белыми границами (linewidth=2.5).
    - В центре: общая сумма трат.
    - В легенде: Название — Сумма (Процент).
    - Мелкие сектора (< 4%) не имеют текста процентов внутри, чтобы не сливаться.

    Фигура matplotlib всегда закрывается в finally, даже если рендер или
    сохранение завершились ошибкой: иначе фигуры копились бы в памяти.
    """
    if not data:
        return None

    # Сортируем данные по убыванию суммы для аккуратного вида
    sorted_data = sorted(data, key=lambda x: x[1], reverse=True)
    categories = [row[0] for row in sorted_data]
    amounts = [row[1] for row in sorted_data]
    total_amount = sum(amounts)

    if total_amount <= 0:
        return None

    # 1. Палитра: 10 сбалансированных, приглушенных цветов
    colors = [
        '#4F6D7A', '#5C80BC', '#E07A5F', '#3D405B', '#81B29A',
        '#F2CC8F', '#6D597A', '#B5657A', '#457B9D', '#2A9D8F'
    ]

    fig, ax = plt.subplots(figsize=(9, 5.2), dpi=220)
    try:
        fig.patch.set_facecolor('white')

        def _autopct(pct: float) -> str:
            return f'{pct:.1f}%' if pct >= 4.0 else ''

        # 2. Кольцевая диаграмма (Donut) с разделителями
        wedges, _, _ = ax.pie(
            amounts,
            colors=colors[:len(amounts)],
            startangle=90,
            counterclock=False,
            autopct=_autopct,
            pctdistance=0.77,
            wedgeprops=dict(width=0.44, edgecolor='white', linewidth=2.5),
            textprops=dict(color='white', fontweight='bold', fontsize=9.5),
        )

        # 3. Текст в центре (Общая сумма)
        ax.text(0, 0.08, 'Всего трат',
                ha='center', va='center',
                fontsize=10, color='#6C757D')
        ax.text(0, -0.08, f'{format_amount(total_amount)} ₽',
                ha='center', va='center',
                fontsize=13, fontweight='bold', color='#212529')

        # 4. Легенда с суммами и процентами
        legend_labels = []
        for cat, amt in zip(categories, amounts):
            pct = (amt / total_amount) * 100
            # Сокращение длинных названий
            display_name = (cat[:15] + '…') if len(cat) > 16 else cat
            legend_labels.append(
                f"{display_name} — {format_amount(amt)} ₽ ({pct:.1f}%)"
            )

        ax.legend(
            wedges,
            legend_labels,
            title='Категории',
            loc='center left',
            bbox_to_anchor=(1.0, 0.5),
            frameon=False,
            fontsize=12,  # было 9.5 — размер текста категорий
            title_fontsize=13.5,  # было 11 — размер заголовка «Категории»
            labelspacing=0.9,  # чуть больше отступ между строками для читаемости
        )

        buf = io.BytesIO()
        fig.savefig(
            buf,
            format='png',
            dpi=220,
            bbox_inches='tight',
            pad_inches=0.25,
            facecolor='white'
        )
        buf.seek(0)
        return buf
    finally:
        plt.close(fig)
