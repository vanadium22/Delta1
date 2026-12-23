$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$d = [Console]::In.ReadToEnd() | ConvertFrom-Json
$bmp = [Drawing.Bitmap]::new(1080,480)
$g = [Drawing.Graphics]::FromImage($bmp)
$g.Clear([Drawing.Color]::White)
$g.SmoothingMode = 'AntiAlias'
$font = [Drawing.Font]::new('Microsoft YaHei',14)
$title = [Drawing.Font]::new('Microsoft YaHei',19,[Drawing.FontStyle]::Bold)
$ink = [Drawing.Brushes]::MidnightBlue
$colors = @([Drawing.Color]::Teal, [Drawing.Color]::Chocolate)
$labels = @('OCI 组合','沪深300')
$n = $d.days.Count
$points = $d.series
$columns = 2
$caption = '累计收益  /  建仓收盘为基准'
if ($d.history) { $caption = '历史模拟  /  最新固定权重' }
$first = $d.days[0]
$last = $d.days[-1]
if ($n -eq 1) {
    $points = @(@(0,0),@($d.first,0))
    $columns = 1
    $n = 2
    $caption = '建仓日收益  /  ' + $first
    $first = '成交成本'
    $last = '收盘市值'
}
$g.DrawString($caption,$title,$ink,32,18)
$limits = @(0) + @($points | ForEach-Object { $_[0]; $_[1] })
$range = $limits | Measure-Object -Minimum -Maximum
$pad = [Math]::Max(0.0001, ($range.Maximum-$range.Minimum)*0.12)
$high = $range.Maximum+$pad
$span = $high-$range.Minimum+$pad
for ($i=0; $i -le 4; $i++) {
    $y = 95+80*$i
    $g.DrawLine([Drawing.Pens]::Gainsboro,132,$y,1030,$y)
    $g.DrawString(('{0:0.00%}' -f ($high-$span*$i/4)),$font,$ink,12,($y-14))
}
$g.DrawString($first,$font,$ink,126,430)
$g.DrawString($last,$font,$ink,900,430)
for ($j=0; $j -lt $columns; $j++) {
    $pen = [Drawing.Pen]::new($colors[$j],4)
    $brush = [Drawing.SolidBrush]::new($colors[$j])
    $g.DrawString(($labels[$j] + ('  {0:0.000%}' -f $points[-1][$j])),$font,$brush,(600+220*$j),31)
    for ($i=0; $i -lt $n; $i++) {
        $x = 132+898*$i/($n-1)
        $y = 95+320*($high-$points[$i][$j])/$span
        if ($i) { $g.DrawLine($pen,[float]$px,[float]$py,[float]$x,[float]$y) }
        if ($i -eq 0 -or $i -eq ($n-1)) { $g.FillEllipse($brush,($x-5),($y-5),10,10) }
        $px = $x
        $py = $y
    }
}
$bmp.Save($d.path,[Drawing.Imaging.ImageFormat]::Png)
$g.Dispose()
$bmp.Dispose()
