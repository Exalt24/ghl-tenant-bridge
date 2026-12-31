# Builds sample_legacy.mdb, a small made-up Access database with the faults a legacy file really has:
# the same customer typed twice, blank names, broken emails, jobs that point at no customer.
# DAO 3.6 (the Jet engine that ships with Windows) is 32-bit only, so run it with the 32-bit PowerShell:
#   C:\Windows\SysWOW64\WindowsPowerShell\v1.0\powershell.exe -ExecutionPolicy Bypass -File build_sample_mdb.ps1
param([string]$Out = (Join-Path $PSScriptRoot "sample_legacy.mdb"))

$ErrorActionPreference = "Stop"
if ([Environment]::Is64BitProcess) { throw "Run this with the 32-bit PowerShell (SysWOW64): DAO 3.6 has no 64-bit build." }
if (Test-Path $Out) { Remove-Item $Out }

# A text value for an SQL statement: quotes doubled, an empty value stored as Null.
function Text([string]$value) { if ($value) { "'" + $value.Replace("'", "''") + "'" } else { "Null" } }

$engine = New-Object -ComObject DAO.DBEngine.36
$db = $engine.CreateDatabase($Out, ";LANGID=0x0409;CP=1252;COUNTRY=0", 64)   # 64 = Jet 4.0 file
try {
    $db.Execute("CREATE TABLE Customers (CustomerID LONG CONSTRAINT pkCustomers PRIMARY KEY, FullName TEXT(80), Phone TEXT(30), Email TEXT(80), City TEXT(40), CreatedOn DATETIME)")
    $db.Execute("CREATE TABLE Jobs (JobID LONG CONSTRAINT pkJobs PRIMARY KEY, CustomerID LONG, Service TEXT(60), Status TEXT(20), Amount CURRENCY, JobDate DATETIME)")

    # Not enforced on purpose (2 = dbRelationDontEnforce): the old file let jobs point at customers that are gone.
    $relation = $db.CreateRelation("CustomersJobs", "Customers", "Jobs", 2)
    $field = $relation.CreateField("CustomerID")
    $field.ForeignName = "CustomerID"
    $relation.Fields.Append($field)
    $db.Relations.Append($relation)

    $customers = @(
        @(1,  "Maria Santos",    "(415) 555-0134",  "maria.santos@example.com",  "Daly City",  "2025-03-04"),
        @(2,  "MARIA SANTOS",    "415.555.0134",    "Maria.Santos@example.com ", "Daly City",  "2025-09-18"),
        @(3,  "James Okafor",    "+1 415 555 0177", "james.okafor@example.com",  "Oakland",    "2025-04-11"),
        @(4,  "Priya Nair",      "415-555-0102",    "priya.nair@example",        "San Mateo",  "2025-05-02"),
        @(5,  "",                "4155550199",      "frontdesk@example.com",     "Oakland",    "2025-05-20"),
        @(6,  "Lee, Daniel",     "555-0147",        "dlee@example.com",          "Berkeley",   "2025-06-07"),
        @(7,  "Ana Reyes",       "",                "",                          "Alameda",    "2025-07-15"),
        @(8,  "Tom  Becker",     "(510) 555-0166",  "tom.becker@example.com",    "Fremont",    "2025-08-01"),
        @(9,  "Thomas Becker",   "510 555 0166",    "",                          "Fremont",    "2026-01-12"),
        @(10, "Grace Lim",       "",                "grace.lim@example.com",     "San Bruno",  "2026-02-03")
    )
    foreach ($c in $customers) {
        $db.Execute("INSERT INTO Customers (CustomerID, FullName, Phone, Email, City, CreatedOn) VALUES ($($c[0]), $(Text $c[1]), $(Text $c[2]), $(Text $c[3]), $(Text $c[4]), #$($c[5])#)", 128)
    }

    $jobs = @(
        @(101, 1,  "Gutter cleaning", "Complete",  180,  "2025-03-10"),
        @(102, 2,  "Roof inspection", "Complted",  95,   "2025-09-22"),
        @(103, 3,  "Fence repair",    "Complete",  640,  "2025-04-19"),
        @(104, 4,  "Window cleaning", "Quoted",    220,  "2025-05-09"),
        @(105, 5,  "Deck staining",   "Complete",  910,  "2025-05-28"),
        @(106, 6,  "Gutter cleaning", "Cancelled", 180,  "2025-06-12"),
        @(107, 8,  "Pressure wash",   "Complete",  260,  "2025-08-05"),
        @(108, 9,  "Pressure wash",   "complete ", 260,  "2026-01-15"),
        @(109, 42, "Fence repair",    "Complete",  500,  "2025-10-02"),
        @(110, 10, "Roof inspection", "Scheduled", -95,  "2026-02-10"),
        @(111, 10, "Roof inspection", "Scheduled", 95,   $null),
        @(112, 7,  "Deck staining",   "Quoted",    870,  "2025-07-20")
    )
    foreach ($j in $jobs) {
        $date = if ($j[5]) { "#$($j[5])#" } else { "Null" }
        $db.Execute("INSERT INTO Jobs (JobID, CustomerID, Service, Status, Amount, JobDate) VALUES ($($j[0]), $($j[1]), $(Text $j[2]), $(Text $j[3]), $($j[4]), $date)", 128)
    }

    # Saved queries, visible in the Access query list.
    [void]$db.CreateQueryDef("qRepeatedEmails", "SELECT LCase(Trim(Email)) AS EmailKey, Count(*) AS Copies FROM Customers WHERE Email Is Not Null GROUP BY LCase(Trim(Email)) HAVING Count(*) > 1")
    [void]$db.CreateQueryDef("qJobsWithoutCustomer", "SELECT Jobs.* FROM Jobs LEFT JOIN Customers ON Jobs.CustomerID = Customers.CustomerID WHERE Customers.CustomerID Is Null")
    [void]$db.CreateQueryDef("qRevenueByCustomer", "SELECT Customers.CustomerID, Customers.FullName, Sum(Jobs.Amount) AS Revenue FROM Customers INNER JOIN Jobs ON Customers.CustomerID = Jobs.CustomerID WHERE Trim(Jobs.Status) = 'Complete' GROUP BY Customers.CustomerID, Customers.FullName")
}
finally {
    $db.Close()
}
"built $Out ($($customers.Count) customers, $($jobs.Count) jobs, 3 saved queries)"
