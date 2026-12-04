/* HRPAY operational enhancements — preserves existing records and UI. */
(function () {
  "use strict";

  const originalPayrollRows = window.payrollRows;

  function dateAtNoon(value) { return new Date(value + "T12:00:00"); }
  function isWorkingDay(value) {
    const day = dateAtNoon(value).getDay();
    return Array.isArray(workingDays) && workingDays.includes(day);
  }
  function eachDate(start, end, callback) {
    if (!start || !end || end < start) return;
    const cursor = dateAtNoon(start);
    const last = dateAtNoon(end);
    while (cursor <= last) {
      callback(cursor.getFullYear() + "-" + String(cursor.getMonth()+1).padStart(2,"0") + "-" + String(cursor.getDate()).padStart(2,"0"));
      cursor.setDate(cursor.getDate()+1);
    }
  }
  function paidApprovedLeave(employeeId, date) {
    return leaves.some(l => l.id === employeeId && l.status === "Approved" && l.type !== "Unpaid" && l.start <= date && l.end >= date);
  }

  // Server-authoritative snapshot remains the sync layer; this calculation
  // now infers missing scheduled workdays and excludes approved paid leave.
  window.payrollRows = function (month) {
    const first = month + "-01";
    const monthStart = dateAtNoon(first);
    const monthEndDate = new Date(monthStart.getFullYear(), monthStart.getMonth()+1, 0);
    const monthEnd = monthEndDate.getFullYear()+"-"+String(monthEndDate.getMonth()+1).padStart(2,"0")+"-"+String(monthEndDate.getDate()).padStart(2,"0");
    const todayString = today();
    const cutoff = month === monthNow() ? (todayString < monthEnd ? todayString : monthEnd) : (month < monthNow() ? monthEnd : first);
    const isFutureMonth = month > monthNow();

    return employees.filter(e => e.status === "Active").map(e => {
      const monthRows = attendance.filter(a => a.id === e.id && a.date >= first && a.date <= cutoff);
      const presentDates = new Set(monthRows.filter(a => a.in).map(a => a.date));
      const explicitAbsent = new Set(monthRows.filter(a => !a.in).map(a => a.date));
      let scheduled = 0, absent = 0, present = 0, paidLeaveCount = 0;

      if (!isFutureMonth) {
        eachDate(first, cutoff, date => {
          if (!isWorkingDay(date) || (e.joining && date < e.joining)) return;
          scheduled++;
          if (presentDates.has(date)) { present++; return; }
          if (paidApprovedLeave(e.id, date)) { paidLeaveCount++; return; }
          // Missing record and explicit no-check-in both count as absence.
          if (explicitAbsent.has(date) || !presentDates.has(date)) absent++;
        });
      }

      const late = monthRows.filter(a => isWorkingDay(a.date) && a.in && ["Late", "Very Late", "Critical Late"].includes(classification(e, a.in))).length;
      const adj = adjustments[e.id + "_" + month] || {bonus:0,overtime:0,rate:200,advance:0,other:0,tax:0};
      const base = Number(e.salary) || 0;
      const dayRate = base / Math.max(1, Number(settings.workingDays) || 26);
      const lateDeductionDays = Math.floor(late / 3) * 0.5;
      const deductionDays = absent + lateDeductionDays;
      const absenceDeduction = Math.min(base, dayRate * deductionDays);
      const otherDeductions = Number(adj.advance||0) + Number(adj.other||0) + Number(adj.tax||0);
      const deduction = Math.min(base, absenceDeduction + otherDeductions);
      const overtime = Number(adj.overtime||0) * Number(adj.rate||0);
      const bonus = Number(adj.bonus||0);
      const net = Math.max(0, base + bonus + overtime - deduction);
      return {e,base,absent,late,overtime,bonus,advance:Number(adj.advance||0),deduction,net,adj,scheduled,present,paidLeaveCount,lateDeductionDays,deductionDays};
    });
  };

  // Never erase an employee's attendance/leave history when removing access.
  window.deleteEmployee = function (id) { window.deactivateEmployee(id); };
  window.deactivateEmployee = function (id) {
    const e = employee(id);
    if (!e) return;
    if (!confirm("Deactivate " + e.name + "? All attendance, leave and payroll history will be preserved.")) return;
    e.status = "Inactive";
    persist(); log("Deactivated employee: " + id); renderAll();
  };

  // Restore into the actual top-level application state (not window properties).
  window.restoreData = function (event) {
    const file = event && event.target && event.target.files && event.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = async function () {
      try {
        const data = JSON.parse(reader.result);
        const allowed = ["employees","attendance","leaves","shifts","adjustments","users","notifications","activities","settings","workingDays"];
        for (const key of allowed) {
          if (Object.prototype.hasOwnProperty.call(data,key)) {
            if (["employees","attendance","leaves","shifts","users","notifications","activities","workingDays"].includes(key) && !Array.isArray(data[key])) throw new Error("Invalid " + key + " data");
            if (["adjustments","settings"].includes(key) && (!data[key] || typeof data[key] !== "object" || Array.isArray(data[key]))) throw new Error("Invalid " + key + " data");
          }
        }
        if (!Array.isArray(data.employees) || !Array.isArray(data.attendance)) throw new Error("Backup is missing required employee/attendance data");
        if (!confirm("Restore this backup? Current records will be replaced. Download a backup first if needed.")) return;
        if (data.employees) employees = data.employees;
        if (data.attendance) attendance = data.attendance;
        if (data.leaves) leaves = data.leaves;
        if (data.shifts) shifts = data.shifts;
        if (data.adjustments) adjustments = data.adjustments;
        if (data.users) users = data.users;
        if (data.notifications) notifications = data.notifications;
        if (data.activities) activities = data.activities;
        if (data.settings) settings = data.settings;
        if (data.workingDays) workingDays = data.workingDays;
        persist(); log("Restored HRPAY backup"); loadSettings(); renderAll();
        if (window.HRPAYSyncNow && !(await window.HRPAYSyncNow())) throw new Error("Backup is loaded locally but could not be synchronized to the central database. Keep the backend online and retry.");
        alert("Backup restored and synchronized successfully.");
      } catch (error) { alert("Backup restore failed: " + error.message); }
      finally { event.target.value = ""; }
    };
    reader.readAsText(file);
  };


  // Export the authoritative central snapshot rather than a potentially stale browser cache.
  window.backupData = async function () {
    try {
      if (window.HRPAYRequest) {
        const result = await window.HRPAYRequest("/snapshot");
        if (!result.snapshot) throw new Error("No central HRPAY snapshot is available yet.");
        const payload = { ...result.snapshot, _hrpay_backup: { format: 1, created_at: new Date().toISOString(), source: "central-backend" } };
        const blob = new Blob([JSON.stringify(payload, null, 2)], {type:"application/json"});
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a"); link.href=url; link.download="hrpay-backup-"+today()+".json"; link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        return;
      }
      throw new Error("Sign in to the HRPAY backend before creating a central backup.");
    } catch (error) { alert("Backup failed: " + error.message); }
  };

  // Dashboard absence count follows the same schedule and paid-leave policy.
  const baseRenderDashboard = window.renderDashboard;
  window.renderDashboard = function () {
    baseRenderDashboard();
    const date = today();
    const active = employees.filter(e => e.status === "Active");
    const present = new Set(attendance.filter(a => a.date === date && a.in).map(a => a.id));
    const onLeave = new Set(leaves.filter(l => l.status === "Approved" && l.type !== "Unpaid" && l.start <= date && l.end >= date).map(l => l.id));
    const absent = active.filter(e => isWorkingDay(date) && !present.has(e.id) && !onLeave.has(e.id)).length;
    const leaveCount = active.filter(e => onLeave.has(e.id)).length;
    const el = document.getElementById("absentCount"); if (el) el.textContent = absent;
    const leaveEl = document.getElementById("leaveCount"); if (leaveEl) leaveEl.textContent = leaveCount;
    const percent = document.getElementById("attendancePercent");
    const expected = Math.max(0, active.length - leaveCount);
    if (percent) percent.textContent = expected ? Math.round(present.size / expected * 100) + "%" : "—";
  };

  // Add a scheduled absence report without creating fake attendance rows.
  window.generateReport = function () {
    const start = $("rStart").value || monthNow()+"-01";
    const end = $("rEnd").value || today();
    const selected = $("rEmployee").value || "ALL";
    if (end < start) return alert("End date cannot be before start date.");
    const rows = [];
    eachDate(start,end,date => {
      if (!isWorkingDay(date)) return;
      employees.filter(e => e.status === "Active" && (!e.joining || e.joining <= date) && (selected === "ALL" || e.id === selected)).forEach(e => {
        const a = attendance.find(x => x.id === e.id && x.date === date);
        if (a && a.in) rows.push({id:e.id,name:e.name,date,checkIn:a.in,checkOut:a.out||"",hours:duration(a.in,a.out),status:classification(e,a.in)});
        else if (paidApprovedLeave(e.id,date)) rows.push({id:e.id,name:e.name,date,checkIn:"",checkOut:"",hours:0,status:"Approved Leave"});
        else rows.push({id:e.id,name:e.name,date,checkIn:"",checkOut:"",hours:0,status:"Absent"});
      });
    });
    lastReport = rows;
    $("reportOutput").innerHTML = `<table><thead><tr><th>Employee</th><th>Date</th><th>In</th><th>Out</th><th>Hours</th><th>Status</th></tr></thead><tbody>${rows.map(r=>`<tr><td>${esc(r.name)} (${esc(r.id)})</td><td>${r.date}</td><td>${esc(r.checkIn||"—")}</td><td>${esc(r.checkOut||"—")}</td><td>${r.hours}</td><td>${badge(r.status)}</td></tr>`).join("") || '<tr><td colspan="6">No scheduled records in this date range.</td></tr>'}</tbody></table>`;
  };

  // Refresh payroll after replacing the calculation and show its deduction basis.
  const originalCalculatePayroll = window.calculatePayroll;
  window.calculatePayroll = function () {
    originalCalculatePayroll();
    const month = $("payMonth").value || monthNow();
    const rows = payrollRows(month);
    const el = $("payrollTotals");
    if (el) el.textContent = `Month: ${month} · Total net payroll: ${money(rows.reduce((s,r)=>s+r.net,0))} · Total deductions: ${money(rows.reduce((s,r)=>s+r.deduction,0))} · Absence deduction: 1 day per missed scheduled workday · Late deduction: 0.5 day per 3 late arrivals`;
  };

  // Add employee-scoped payroll CSV export from the profile dialog.
  window.exportEmployeeData = function (id) {
    const e = employee(id); if (!e) return alert("Employee not found.");
    const history = [...new Set([...attendance.filter(a=>a.id===id).map(a=>a.date.slice(0,7)), ...Object.keys(adjustments).filter(k=>k.startsWith(id+"_")).map(k=>k.slice(id.length+1))])].sort();
    const payroll = history.map(month => { const row = payrollRows(month).find(r=>r.e.id===id); return row ? {month,employee_id:id,name:e.name,basic:row.base,scheduled_days:row.scheduled,absent_days:row.absent,late_count:row.late,late_deduction_days:row.lateDeductionDays,total_deduction:row.deduction,net_salary:row.net} : null; }).filter(Boolean);
    const data = {employee:e,attendance:attendance.filter(a=>a.id===id),leaves:leaves.filter(l=>l.id===id),payroll};
    const url = URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
    const a=document.createElement("a");a.href=url;a.download=id+"-complete-record.json";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  };

  // Re-render after these overrides have been registered.
  if (typeof renderAll === "function") renderAll();
})();
