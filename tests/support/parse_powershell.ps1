# Parses PowerShell blocks taken from a guide, with the PowerShell language parser, and runs none
# of them. tests/support/guide_shells.py writes the blocks as JSON, one object per block with the
# guide's path, the line of its opening fence, the line of its first line of code and the code.
# Each parse error is printed as <guide>:<line>: naming the guide line of the error and the block's
# opening fence, and any error makes the exit code 1. It runs in Windows PowerShell 5.1 and in
# PowerShell 7, so it uses nothing newer than 5.1.
param(
    [Parameter(Mandatory = $true)]
    [string] $BlocksFile
)

$ErrorActionPreference = 'Stop'
$json = Get-Content -Raw -Encoding UTF8 -Path $BlocksFile
# Windows PowerShell 5.1 sends a JSON array down the pipeline as one object; unroll it.
$blocks = @(ConvertFrom-Json -InputObject $json | ForEach-Object { $_ })
$errorCount = 0
foreach ($block in $blocks) {
    $tokens = $null
    $parseErrors = $null
    $parser = [System.Management.Automation.Language.Parser]
    [void]$parser::ParseInput([string]$block.code, [ref]$tokens, [ref]$parseErrors)
    foreach ($parseError in $parseErrors) {
        $line = $block.first_line + $parseError.Extent.StartLineNumber - 1
        $where = '{0}:{1}: in the PowerShell block opened at line {2}' -f $block.path, $line, $block.fence_line
        Write-Output ('{0}: {1}' -f $where, $parseError.Message)
        $errorCount++
    }
}
$shell = 'PowerShell {0} ({1})' -f $PSVersionTable.PSVersion, $PSVersionTable.PSEdition
Write-Output ('parsed {0} blocks with {1}: {2} errors' -f $blocks.Count, $shell, $errorCount)
if ($errorCount -gt 0) {
    exit 1
}
