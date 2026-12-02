const plot = document.querySelector("#monthly-net");
if (plot) {
    const data = plot.dataset.values.split(",").map(Number);
    const draw = () => {
        const width = plot.clientWidth;
        const height = plot.clientHeight;
        if (!width || !height) return;
        const scale = window.devicePixelRatio || 1;
        plot.width = width * scale;
        plot.height = height * scale;
        const ctx = plot.getContext("2d");
        ctx.scale(scale, scale);
        const min = Math.min(0, ...data);
        const max = Math.max(0, ...data);
        const left = 12;
        const top = 12;
        const usableWidth = width - 24;
        const usableHeight = height - 36;
        const x = (i) => left + i * usableWidth / Math.max(1, data.length - 1);
        const y = (v) => max === min ? top + usableHeight / 2 : top + (max - v) * usableHeight / (max - min);
        ctx.strokeStyle = "#71839b";
        ctx.beginPath();
        ctx.moveTo(left, y(0));
        ctx.lineTo(width - left, y(0));
        ctx.stroke();
        ctx.strokeStyle = ctx.fillStyle = "#9ad8ff";
        ctx.lineWidth = 2.5;
        ctx.lineJoin = "round";
        ctx.beginPath();
        data.forEach((v, i) => { if (i === 0) ctx.moveTo(x(i), y(v)); else ctx.lineTo(x(i), y(v)); });
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(x(data.length - 1), y(data[data.length - 1]), 4, 0, 2 * Math.PI);
        ctx.fill();
        ctx.fillStyle = "#c1cfe1";
        ctx.font = "12px system-ui";
        ctx.fillText("1일", left, height - 5);
        if (data.length > 1) {
            ctx.textAlign = "right";
            ctx.fillText(data.length + "일", width - left, height - 5);
        }
    };
    new ResizeObserver(draw).observe(plot);
    draw();
}
