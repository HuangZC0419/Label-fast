# 批量打印目录下所有 PDF（推荐配合 SumatraPDF 使用）
# 用法示例：
#   .\print_pdfs.ps1 -Folder "H:\...\里程碑2备份\标注PDF" -Printer "HP LaserJet Pro M202n"
#   .\print_pdfs.ps1 -Folder "..." -DryRun          # 只列出待打印文件
#
# 说明：
# - SumatraPDF 支持无人值守批量打印（-print-to -silent），免费单文件：
#   https://www.sumatrapdfreader.org/download-free-pdf-viewer
# - 未找到 SumatraPDF 时，脚本会提示下载，不会擅自调用浏览器逐份弹窗。
# - 打印份数、双面等设置请先在打印机默认项里配置好，脚本只负责逐份送印。

param(
    [string]$Folder = ".",
    [string]$Printer = "",
    [string]$Sumatra = "",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $Folder)) {
    Write-Host "[错误] 目录不存在：$Folder" -ForegroundColor Red
    exit 2
}

$pdfs = Get-ChildItem -Path $Folder -Filter *.pdf -File | Sort-Object Name
if ($pdfs.Count -eq 0) {
    Write-Host "[提示] 目录中没有 PDF：$Folder"
    exit 0
}

Write-Host "待打印 PDF：$($pdfs.Count) 个" -ForegroundColor Cyan

if ($DryRun) {
    $pdfs | ForEach-Object { "  {0}" -f $_.Name }
    exit 0
}

if (-not $Printer) {
    Write-Host "[错误] 请用 -Printer 指定打印机名称（可用 Get-Printer 查看）" -ForegroundColor Red
    exit 2
}

# 查找 SumatraPDF
if (-not $Sumatra) {
    $candidates = @(
        "$env:PROGRAMFILES\SumatraPDF\SumatraPDF.exe",
        "${env:PROGRAMFILES(X86)}\SumatraPDF\SumatraPDF.exe",
        "$env:LOCALAPPDATA\SumatraPDF\SumatraPDF.exe",
        "$env:USERPROFILE\Downloads\SumatraPDF.exe"
    )
    $Sumatra = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $Sumatra -or -not (Test-Path $Sumatra)) {
    Write-Host "[提示] 未找到 SumatraPDF.exe。请先下载（免费）：" -ForegroundColor Yellow
    Write-Host "       https://www.sumatrapdfreader.org/download-free-pdf-viewer"
    Write-Host "       然后用 -Sumatra 指定 exe 路径。"
    exit 2
}

$ok = 0
$fail = 0
foreach ($pdf in $pdfs) {
    try {
        & $Sumatra -print-to "$Printer" -silent "$($pdf.FullName)"
        if ($LASTEXITCODE -eq 0) {
            $ok++
            Write-Host ("[{0}/{1}] 已送印 {2}" -f $ok + $fail, $pdfs.Count, $pdf.Name)
        } else {
            $fail++
            Write-Host ("[{0}/{1}] 失败（exit {2}）{3}" -f $ok + $fail, $pdfs.Count, $LASTEXITCODE, $pdf.Name) -ForegroundColor Red
        }
        Start-Sleep -Milliseconds 300
    } catch {
        $fail++
        Write-Host ("失败：{0} - {1}" -f $pdf.Name, $_.Exception.Message) -ForegroundColor Red
    }
}

Write-Host "完成：成功送印 $ok 个，失败 $fail 个" -ForegroundColor Green
