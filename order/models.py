from django.db import models
from django.contrib.auth.models import User
from django.db.models import Sum

from itemmaster.process_order import in_process_order
from itemmaster.models import (ItemMaster, RawMaterial, PouchType, LamiRubber,
                               Process, ItemProcess, Color, ItemColor, ItemImage, AttributeMaster,
                               ItemAttribute)
from customer.models import Customer, Address
from material.models import Unit, Material, MatType, Grade
from preorder.models import JobName
from .choices import jobchoices, orderchoices, SUPPLY_CHOICES, DIRECTION, processchoices
from datetime import datetime, timedelta
from purchase.models import Po


class OrderManager(models.Manager):
    def get_queryset(self):
        return super(OrderManager, self).get_queryset().select_related()


class Order(models.Model):
    customer = models.ForeignKey(Customer, related_name='order', on_delete=models.PROTECT)
    po = models.CharField(max_length=32, blank=True)
    orderdate = models.DateTimeField(auto_now_add=True, )
    podate = models.DateTimeField(blank=True, null=True)
    deliverydate = models.DateTimeField(blank=True, null=True)
    paymentterms = models.IntegerField(null=True, blank=True)
    tax1 = models.DecimalField(max_digits=10, decimal_places=3)
    tax2 = models.DecimalField(max_digits=10, decimal_places=3)
    transport = models.CharField(max_length=64, blank=True)
    remark = models.CharField(max_length=512, null=True, blank=True)
    delivery_at = models.ForeignKey(Address, related_name='order', on_delete=models.PROTECT, null=True, blank=True)
    status = models.CharField(max_length=16, choices=orderchoices, default="Pending", null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    createdby = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name='ordercreated')
    edited = models.DateTimeField(auto_now=True)
    editedby = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name='orderedited')

    objects = OrderManager()

    def __str__(self):
        return f" {self.id} - {self.customer}"

    class Meta:
        ordering = ['-id']


class JobManager(models.Manager):
    def get_queryset(self):
        return super(JobManager, self).get_queryset().select_related()


class Job(models.Model):
    prejob = models.OneToOneField(JobName, on_delete=models.PROTECT, related_name="job", null=True, blank=True)
    joborder = models.ForeignKey(Order, related_name='job', on_delete=models.PROTECT)
    itemmaster = models.ForeignKey(ItemMaster, related_name='jobitem', on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=10, decimal_places=0)
    unit = models.ForeignKey(Unit, related_name='job', on_delete=models.PROTECT)
    rate = models.DecimalField(max_digits=10, decimal_places=3)
    waste = models.DecimalField(max_digits=10, decimal_places=1, blank=True, null=True, default=12)
    jobstatus = models.CharField(max_length=32, choices=jobchoices, default="Account clearance")
    account_clearance_date = models.DateTimeField(null=True, blank=True)
    approvedby = models.ForeignKey(User, on_delete=models.PROTECT, null=True, blank=True)
    marketing_person = models.ForeignKey(User, on_delete=models.PROTECT, null=True, related_name="jobs",
                                         limit_choices_to={'department__department_name': 'marketing',
                                                           'is_active': True})
    dispatch_approval = models.BooleanField(default=False, blank=True)
    dispatch_approval_date = models.DateTimeField(null=True, blank=True)
    dispatch_remark = models.CharField(max_length=256, null=True, blank=True)
    jobremark = models.CharField(max_length=256, blank=True, null=True)
    kgqty = models.DecimalField(max_digits=10, decimal_places=0, blank=True, null=True)
    itemname = models.CharField(max_length=256, )
    invoice = models.CharField(max_length=32, null=True, blank=True)
    barcode = models.CharField(max_length=32, blank=True)
    packsize = models.CharField(max_length=16, default="-")
    replength = models.DecimalField(max_digits=10, decimal_places=1, blank=True, null=True)
    openwidth = models.DecimalField(max_digits=10, decimal_places=1, blank=True, null=True)
    slit_size = models.DecimalField(max_digits=10, decimal_places=1, blank=True, null=True)
    no_of_repeat = models.DecimalField(max_digits=10, decimal_places=1, blank=True, default=0)
    no_of_ups = models.DecimalField(max_digits=10, decimal_places=1, blank=True, default=0)
    cyl_length = models.DecimalField(max_digits=4, decimal_places=0, blank=True, default=0)
    cyl_circum = models.DecimalField(max_digits=10, decimal_places=1, blank=True, default=0)
    printing = models.CharField(max_length=32, choices=[('Surface', 'Surface'),
                                                        ('Reverse', 'Reverse'),
                                                        ('Unprinted', 'Unprinted')], default="Reverse")
    total_gsm = models.DecimalField(max_digits=10, decimal_places=1, blank=True, null=True)
    pouch_weight = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    pouch_per_kg = models.DecimalField(max_digits=10, decimal_places=1, blank=True, null=True)
    pouch_type = models.ForeignKey(PouchType, related_name='jobitemmaster', on_delete=models.PROTECT, blank=True,
                                   null=True)
    supply_form = models.CharField(max_length=16, choices=SUPPLY_CHOICES, default="ROLL")
    film_size = models.IntegerField(default=0)
    remark = models.TextField(null=True, blank=True)
    unwind_direction = models.CharField(max_length=32, choices=DIRECTION, default="ANY")
    lami_rubber = models.ForeignKey(LamiRubber, related_name='jobitemmaster', on_delete=models.SET_NULL, null=True,
                                    blank=True)
    totalpouch = models.DecimalField(max_digits=10, decimal_places=0, blank=True, null=True, default=0)
    totalmeter = models.DecimalField(max_digits=10, decimal_places=1, blank=True, null=True, default=0)
    job_waste = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True, default=0)
    job_repeat_status = models.CharField(max_length=16, choices=[("New", "New"), ("Repeat", "Repeat")], default="New",
                                         blank=True, null=True)
    calculated_waste_percentage = models.DecimalField(max_digits=6, decimal_places=3, null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    createdby = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name='jobcreated')
    edited = models.DateTimeField(auto_now=True)
    editedby = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name='jobedited')

    objects = JobManager()

    def save(self, *args, **kwargs):

        if self.id:
            flag = False
            self.job_waste = self.jobwaste
            self.total_gsm = round((self.totalgsm) or 0, 1)
            self.pouch_weight = round((self.total_gsm or 0) * (self.openwidth or 0) * (self.replength or 0) / 1000000,
                                      2)
            if self.pouch_weight == 0 or self.pouch_weight == None:
                self.pouch_per_kg = 0
            else:
                if str(self.unit) == "KG.":
                    self.kgqty = round(self.quantity, 0)
                    self.totalpouch = round(self.quantity * 1000 / (self.pouch_weight), 0)
                else:
                    self.kgqty = round(self.quantity * self.pouch_weight / 1000, 0)
                    self.totalpouch = self.quantity
                self.pouch_per_kg = round(1000 / (self.pouch_weight), 1)
                self.totalmeter = round(
                    self.kgqty * 1000000 * ((self.waste / 100) + 1) / (self.total_gsm * self.film_size), 0)
            self.calculated_waste_percentage = round(self.std_waste_percentage, 2)

        else:
            flag = True

            baseitem = self.itemmaster
            if baseitem.isnew == "No Jobs":
                self.job_repeat_status = "New"
            else:
                self.job_repeat_status = "Repeat"

            self.itemname = str(baseitem.itemname) + " / " + str(baseitem.itemcustomer)
            self.itemcode = baseitem.itemcode
            self.barcode = baseitem.barcode
            self.packsize = baseitem.packsize
            self.replength = baseitem.replength
            self.openwidth = baseitem.openwidth
            self.slit_size = baseitem.slit_size
            self.no_of_repeat = baseitem.no_of_repeat
            self.no_of_ups = baseitem.no_of_ups
            self.cyl_length = baseitem.cyl_length
            self.cyl_circum = baseitem.cyl_circum
            self.printing = baseitem.printing
            self.total_gsm = baseitem.total_gsm
            self.pouch_weight = baseitem.pouch_weight
            self.pouch_per_kg = baseitem.pouch_per_kg
            self.pouch_type = baseitem.pouch_type
            self.supply_form = baseitem.supply_form
            self.film_size = baseitem.film_size
            self.unwind_direction = baseitem.unwind_direction
            self.lami_rubber = baseitem.lami_rubber
            if self.unit.unit == "KG.":
                self.kgqty = round(self.quantity, 0)
                self.totalpouch = round(self.quantity * 1000 / (self.pouch_weight), 0)
            elif self.unit.unit == "MTR.":
                self.kgqty = round(self.quantity * self.film_size * self.total_gsm / 1000000, 0)
                self.totalpouch = round(self.quantity * 1000 / (self.pouch_weight), 0)
            else:
                self.kgqty = round(self.quantity * self.pouch_weight / 1000, 0)
                self.totalpouch = self.quantity

            self.marketing_person = self.itemmaster.itemcustomer.marketing_person

            self.pouch_per_kg = round(1000 / (self.pouch_weight), 1)
            self.totalmeter = round(
                self.kgqty * 1000000 * ((self.waste / 100) + 1) / (self.total_gsm * self.film_size), 0)

        super(Job, self).save(*args, **kwargs)

        if flag:
            obj = RawMaterial.objects.filter(itemmaster=self.itemmaster)
            if self.quantity > 0:
                for ob in obj:
                    JobMaterial.objects.create(job=self,
                                               materialname=ob.materialname,
                                               item_mat_type=ob.item_mat_type,
                                               item_grade=ob.item_grade, size=ob.size,
                                               micron=ob.micron,
                                               gsm=ob.gsm,
                                               req=round((ob.required / ob.materialname.solid) * 100 * self.kgqty * (
                                                       (self.waste + 100) / 100), 1),
                                               length=round(
                                                   ob.required * self.kgqty * ((self.waste + 100) / 100) * 1000000 / (
                                                           ob.size * ob.gsm), 1)
                                               )

            colors = ItemColor.objects.filter(itemmaster=self.itemmaster)
            for colo in colors:
                JobColor.objects.create(job=self, color=colo.color, remark=colo.remark)

            images = ItemImage.objects.filter(itemname=self.itemmaster)
            for img in images:
                JobImage.objects.create(job=self, imagename=img.imagename)

            jobitemattributes = ItemAttribute.objects.filter(itemmaster=self.itemmaster)
            for att in jobitemattributes:
                JobItemAttribute.objects.create(job=self,
                                                item_attirbuate=att.item_attirbuate, attri_value=att.attri_value)

            proc = in_process_order(ItemProcess.objects.filter(itemmaster=self.itemmaster))
            if self.quantity > 0:
                for pro in proc:
                    prounit = pro.unit.unit
                    if prounit == "NOS.":
                        processqty = self.totalpouch
                    elif prounit == "KG.":
                        processqty = self.kgqty
                    elif prounit == "MTR.":
                        if pro.process.process == "Printing":
                            processqty = self.totalmeter + 200
                        else:
                            processqty = self.totalmeter

                    else:
                        processqty = self.kgqty

                    JobProcess.objects.create(job=self, process=pro.process, unit=pro.unit,
                                              qty=processqty)

            from itemmaster.models import ItemStandardParameter

            jobcoas = ItemStandardParameter.objects.filter(itemmaster=self.itemmaster)

            for itemtestparam in jobcoas:
                JobCoa.objects.create(job=self, standard_parameter=itemtestparam.standard_parameter,
                                      value=itemtestparam.value)

    def __str__(self):
        return f"{self.id} - {self.itemname}"

    class Meta:
        ordering = ['-id']

    @property
    def totalgsm(self):
        result = JobMaterial.objects.filter(job=self).aggregate(Sum('gsm'))
        return result['gsm__sum']

    @property
    def totalmicron(self):
        result = JobMaterial.objects.filter(job=self).aggregate(Sum('micron'))
        return result['micron__sum']

    @property
    def ply(self):
        newresult = JobMaterial.objects.filter(job=self, materialname__state='Film').count()
        return newresult

    @property
    def nearschedule(self):
        return int(datetime.now().strftime("%Y%m%d")) + 2 > int(self.joborder.deliverydate.strftime("%Y%m%d")) and (
                self.jobstatus == "Pending" or self.jobstatus == "Unplanned")

    @property
    def late(self):
        return datetime.now() > self.joborder.deliverydate and (
                self.jobstatus == "Pending" or self.jobstatus == "Unplanned")

    @property
    def oneweek(self):
        return datetime.now() + timedelta(days=7) > self.joborder.deliverydate and (
                self.jobstatus == "Pending" or self.jobstatus == "Unplanned")

    @property
    def twoweek(self):
        return datetime.now() + timedelta(days=14) > self.joborder.deliverydate and (
                self.jobstatus == "Pending" or self.jobstatus == "Unplanned")

    @property
    def threeweek(self):
        return datetime.now() + timedelta(days=21) > self.joborder.deliverydate and (
                self.jobstatus == "Pending" or self.jobstatus == "Unplanned")

    @property
    def fourweek(self):
        return datetime.now() + timedelta(days=28) > self.joborder.deliverydate and (
                self.jobstatus == "Pending" or self.jobstatus == "Unplanned")

    @property
    def pouchqty(self):
        newresult = (self.kgqty or 0) * (self.pouch_per_kg or 0)
        return newresult

    @property
    def trim_waste(self): #trim taken 17mm instead of 15mm to compensate waste qty.
        return round(17 * self.kgqty / self.film_size, 2) or 0

    @property
    def pouching_waste(self):
        if self.jobprocess.filter(process__process="Pouching").exists(): # 3% waste + 150 pouch waste
            return round((float(self.kgqty) * 0.003) + float(self.pouch_weight) * 0.15 or 0, 2)
        else:
            return 0

    @property
    def standy_punch_waste(self):
        if "standy" in str(self.pouch_type).lower():
            return round(float(self.pouchqty or 0) * float(self.total_gsm / 1000 or 0) * 3.14 * 0.01 * 0.01 * 2, 2)
        else:
            return 0

    @property
    def D_punch_waste(self):
        if "d cut" in str(self.pouch_type).lower():
            return round(float(self.pouchqty) * float(self.total_gsm) * 0.05 * 0.02 * 2 / 1000, 2)
        else:
            return 0

    @property
    def other_waste(self):
        return round(0.005 * float(self.kgqty or 2)) + 2

    @property
    def printed_waste(self):
        if self.jobprocess.filter(process__process="Printing").exists():
            printingfilm = self.jobmaterial.filter(materialname__name="PET").first()
            if printingfilm:
                printwaste = round(float(printingfilm.gsm) * float(printingfilm.size) *
                                   0.0005*(1+float(self.totalmeter or 0)/18000) + 2, 2)
                return printwaste or 0
            else:
                return 0
        else:
            return 0

    @property
    def printed_waste1(self):
        if self.jobprocess.filter(process__process="Printing").exists():
            printingfilm = self.jobmaterial.filter(materialname__name="PET").first()
            if printingfilm:
                printwaste = round(float(printingfilm.gsm) * float(printingfilm.size) *
                                   0.0004+ 2, 2)
                return printwaste or 0
            else:
                return 0
        else:
            return 0

    @property
    def std_waste_kg(self):
        return round(float(self.printed_waste) +
                     float(self.pouching_waste) +
                     float(self.other_waste) +
                     float(self.trim_waste) +
                     float(self.standy_punch_waste) +
                     float(self.D_punch_waste), 2)

    @property
    def std_waste_percentage(self):
        if self.kgqty:
            return round(float(self.std_waste_kg or 0) * 100 / (float(self.kgqty) + float(self.std_waste_kg)), 2)
        else:
            return 0

    @property
    def jobwaste_old_func(self):

        from production.models import ProdInput, Stockdetail, ProdReport

        allreport_id = ProdReport.objects.filter(prodprocess__job=self).values_list('id', flat=True)
        allinput = ProdInput.objects.filter(prodreport__prodprocess__job=self).select_related()
        alloutput = Stockdetail.objects.filter(content_type__model="prodreport",
                                               object_id__in=allreport_id).select_related()
        netinput = 0
        netoutput = 0
        matedetail = {}
        context = {}
        for item in allinput:
            if not matedetail.get(item.material):
                matedetail[item.material] = round((-item.wtgain or 0), 3)
            else:
                matedetail[item.material] = round(matedetail[item.material] + (-item.wtgain or 0), 3)

        for item in alloutput:
            if not matedetail.get(item):
                matedetail[item] = round((item.recieved or 0), 3)
            else:
                matedetail[item] = round(matedetail[item] + (item.recieved or 0), 3)

        for key in matedetail:
            if matedetail[key] < -0.0001:
                netinput = round(netinput + matedetail[key], 3)
            elif matedetail[key] > 0.0001:
                if not 'WASTE' in key.__str__():
                    netoutput = round(netoutput + matedetail[key], 3)

        netwaste = netinput + netoutput
        wastepercent = 0
        if not netinput == 0:
            wastepercent = round(netwaste * 100 / netinput, 3)
        context['wastepercent'] = wastepercent
        return context['wastepercent']

    def _waste_summary(self):
        """
        Single source of truth for waste calculations, shared by the
        `jobwaste` property and the jobdetail view — avoids the two
        drifting apart from separate calculation paths.

        Returns a dict with:
            inputdetail   — breakdown table {material_name: {qty, input, amount}}
            netinput      — sum of negative (consumed) quantities
            netoutput     — sum of positive non-waste quantities, from cost summary
            wastekg       — sum of positive quantities tagged 'WASTE'
            totalwaitgain — sum of raw input quantities (pre-yield-loss)
            wastepercent  — (netinput + netoutput) * 100 / netinput
            cost          — from _production_cost_summary()
        """
        inputdetail = {}

        for a in self.jobprocess.all():
            for b in a.jobreport.all():
                for c in b.prodinput.all():
                    key = c.material.full_name
                    qty = round((-c.wtgain or 0), 3)
                    amt = round(((c.material.rate or 0) * (c.inputqty or 0)), 3)
                    if key not in inputdetail:
                        inputdetail[key] = {"qty": qty, "input": round((-c.inputqty or 0), 3), "amount": amt}
                    else:
                        inputdetail[key]["qty"] += qty
                        inputdetail[key]["input"] += round((-c.inputqty or 0), 3)
                        inputdetail[key]["amount"] += amt

                for d in b.output.all():
                    key = d.full_name
                    qty = round((d.recieved or 0), 3)
                    if key not in inputdetail:
                        inputdetail[key] = {"qty": qty, "input": qty, "amount": 0}
                    else:
                        inputdetail[key]["qty"] += qty
                        inputdetail[key]["input"] += qty

        netinput = 0
        totalwaitgain = 0
        wastekg = 0
        for key, val in inputdetail.items():
            if val["qty"] < -0.0001:
                netinput = round(netinput + val["qty"], 3)
                totalwaitgain = round(totalwaitgain + val["input"], 3)
            elif val["qty"] > 0.0001 and 'WASTE' in key:
                wastekg = round(wastekg + val["qty"], 3)

        cost, netoutput = self._production_cost_summary()

        wastepercent = 0
        if netinput != 0:
            wastepercent = round((netinput + netoutput) * 100 / netinput, 3)

        return {
            'inputdetail': inputdetail,
            'netinput': netinput,
            'netoutput': netoutput,
            'wastekg': wastekg,
            'totalwaitgain': totalwaitgain,
            'wastepercent': wastepercent,
            'cost': cost,
        }

    @property
    def jobwaste(self):
        return self._waste_summary()['wastepercent']

    @property
    def job_disptached(self):
        from production.models import Stockdetail
        obj = Stockdetail.objects.filter(prodreports__prodprocess__job=self, qc_status="Finished")
        return obj

    @property
    def totalreq(self):
        materials = self.jobmaterial.all()
        result = {}
        result['requirment'] = 0
        for mate in materials:
            result['requirment'] += mate.req * mate.density
        return round(result['requirment'], 2)

    @property
    def kgrate(self):
        if self.unit.unit == "KG.":
            return self.rate

        elif self.unit.unit == "NOS.":
            return round(self.rate * self.pouch_per_kg, 0)
        return 0

    def _production_cost_summary(self):
        from production.models import ProdInput, Stockdetail, ProdReport
        from django.contrib.contenttypes.models import ContentType

        report_ids = list(ProdReport.objects.filter(
            prodprocess__job=self
        ).values_list('id', flat=True))

        # Build the same inputdetail dict as the view
        inputdetail = {}

        # --- inputs (consumed materials) ---
        inputs = ProdInput.objects.filter(
            prodreport__in=report_ids
        ).select_related('material__materialname', 'material__item_mat_type', 'material__item_grade')

        for inp in inputs:
            key = inp.material.mate_name
            qty = round((-inp.wtgain or 0), 3)
            amount = round(((inp.material.rate or 0) * (inp.inputqty or 0)), 3)
            if key not in inputdetail:
                inputdetail[key] = {"qty": qty, "amount": amount}
            else:
                inputdetail[key]["qty"] += qty
                inputdetail[key]["amount"] += amount

        # --- outputs (produced rolls) ---
        ct = ContentType.objects.get_for_model(ProdReport)
        outputs = Stockdetail.objects.filter(
            content_type=ct,
            object_id__in=report_ids,
        ).select_related('materialname', 'item_mat_type', 'item_grade')

        for out in outputs:
            key = out.mate_name
            qty = round((out.recieved or 0), 3)
            if key not in inputdetail:
                inputdetail[key] = {"qty": qty, "amount": 0}
            else:
                inputdetail[key]["qty"] += qty  # cancels against input if same material

        # --- summarise, same logic as view ---
        cost = 0
        netoutput = 0
        for key, val in inputdetail.items():
            if val["qty"] < -0.0001:  # net consumed → external raw material
                cost += val["amount"]
            elif val["qty"] > 0.0001:  # net produced → finished output
                if 'WASTE' not in key:
                    netoutput = round(netoutput + val["qty"], 3)

        return round(cost, 3), netoutput

    @property
    def cost(self):
        cost, _ = self._production_cost_summary()
        return cost

    @property
    def salecost(self):
        _, netoutput = self._production_cost_summary()
        return round(netoutput * self.kgrate, 3)

    @property
    def profit(self):
        cost, netoutput = self._production_cost_summary()
        salecost = round(netoutput * self.kgrate, 3)
        difference = round(salecost - cost, 3)
        per_kg = round(difference / netoutput, 3) if netoutput else 0
        return {"difference": difference, "per_kg": per_kg}

    @property
    def netoutput(self):
        _, netoutput = self._production_cost_summary()
        return netoutput


class JobMaterialManager(models.Manager):
    def get_queryset(self):
        return super(JobMaterialManager, self).get_queryset().select_related()


class JobMaterial(models.Model):
    job = models.ForeignKey(Job, related_name='jobmaterial', on_delete=models.CASCADE)
    materialname = models.ForeignKey(Material, related_name='jobmaterial', on_delete=models.PROTECT)
    item_mat_type = models.ForeignKey(MatType, related_name='jobmaterial', on_delete=models.PROTECT)
    item_grade = models.ForeignKey(Grade, related_name='jobmaterial', on_delete=models.PROTECT)
    size = models.IntegerField(null=True)
    micron = models.DecimalField(max_digits=10, decimal_places=3, null=True)
    gsm = models.DecimalField(max_digits=10, decimal_places=3, blank=True, null=True)
    req = models.DecimalField(max_digits=10, decimal_places=1, blank=True, null=True)
    available = models.DecimalField(max_digits=10, decimal_places=1, blank=True, null=True)
    to_order = models.DecimalField(max_digits=10, decimal_places=1, blank=True, null=True)
    orderedqty = models.DecimalField(max_digits=10, decimal_places=1, default=0.0)
    receivedqty = models.DecimalField(max_digits=10, decimal_places=1, default=0.0)
    po = models.ForeignKey(Po, related_name='jobmaterial', on_delete=models.PROTECT, blank=True, null=True)
    created = models.DateTimeField(auto_now_add=True)
    length = models.DecimalField(max_digits=10, decimal_places=1, blank=True, null=True)
    createdby = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT,
                                  related_name='jobmaterialcreated')
    edited = models.DateTimeField(auto_now=True)
    editedby = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name='jobmaterialedited')

    objects = JobMaterialManager()

    def __str__(self):
        return f" {self.materialname}-{self.item_mat_type}-{self.item_grade}-{self.size}mm X {self.micron} = {self.req}"

    @property
    def mat_length(self):
        if self.required and self.gsm and self.size:
            return round(self.required * 1000000 / (self.micron * self.materialname.density * self.size), 1)
        else:
            return None

    @property
    def required(self):
        result = JobMaterial.objects.filter(job=self.job).aggregate(Sum('gsm'))
        if result['gsm__sum'] is None or result['gsm__sum'] == 0:
            result['gsm__sum'] = self.micron * self.materialname.density
        return round((self.gsm or 0) * (self.job.kgqty or 0) * ((self.job.waste + 100) / 100) / result['gsm__sum'],
                     2)

    @property
    def material(self):
        return f'{self.materialname} - {self.item_mat_type} - {self.item_grade} =  {self.size}mm X {self.micron}Mic '

    @property
    def avail(self):
        from production.models import JobMaterialStatus
        result = JobMaterialStatus.objects.filter(jobmaterial=self).aggregate(Sum('qty'))
        return round((result['qty__sum'] or 0), 1)

    def save(self, *args, **kwargs):
        if self.job.film_size != 0:
            self.gsm = round(
                self.materialname.density * self.micron * self.size * self.materialname.weightgain / self.job.film_size,
                3)
        else:
            self.gsm = self.micron * self.materialname.density * self.materialname.weightgain
        self.length = self.mat_length
        self.available = self.avail
        self.to_order = (self.req or 0) - (self.available or 0) - (self.orderedqty or 0) + (self.receivedqty or 0)
        super(JobMaterial, self).save(*args, **kwargs)


class JobProcessManager(models.Manager):
    def get_queryset(self):
        return super(JobProcessManager, self).get_queryset().select_related()


class JobProcess(models.Model):
    job = models.ForeignKey(Job, related_name='jobprocess', on_delete=models.CASCADE)
    process = models.ForeignKey(Process, related_name='jobprocess', on_delete=models.PROTECT)
    qty = models.DecimalField(max_digits=10, decimal_places=1, null=True, blank=True)
    unit = models.ForeignKey(Unit, null=True, blank=True, on_delete=models.PROTECT)
    status = models.CharField(max_length=16, choices=processchoices, default="Pending")
    process_count = models.PositiveSmallIntegerField(default=1, null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    createdby = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT,
                                  related_name='jobprocesscreated')
    edited = models.DateTimeField(auto_now=True)
    editedby = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name='jobprocessedited')

    objects = JobProcessManager()

    def __str__(self):
        if self.process.process == "Lamination":
            return str(self.job) + "/" + str(self.id) + "/" + str(self.process) + " - " + str(
                self.process_count + 1) + "Ply"
        else:
            return str(self.job) + "/" + str(self.id) + "/" + str(self.process)

    def save(self, *args, **kwargs):
        if not self.id:
            processcount = self.job.jobprocess.filter(process=self.process).count()
            self.process_count = processcount + 1
        super(JobProcess, self).save(*args, **kwargs)

    @property
    def jobdispatch(self):
        result = JobMaterial.objects.filter(job=self.job).aggregate(Sum('gsm'))
        return result

    @property
    def pendingqty(self):
        if self.status == "Completed":
            return 0
        else:
            from production.models import ProdReport
            producedqty = ProdReport.objects.filter(prodprocess=self).aggregate(Sum('qty'))
            result = max(self.qty - (producedqty['qty__sum'] or 0), 0)
            return round(result)

    @property
    def produced_qty(self):
        from production.models import ProdReport
        result = ProdReport.objects.filter(prodprocess=self).aggregate(Sum('qty'))
        return round(result["qty__sum"] or 0)

    @property
    def no_of_ply(self):
        if self.process.process == "Lamination":
            return self.process.process + " " + str(self.process_count + 1) + "Ply"
        else:
            return self.process.process


class JobColor(models.Model):
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name='jobcolors', null=True, blank=True)
    color = models.ForeignKey(Color, on_delete=models.PROTECT, related_name='jobcolors', null=True, blank=True)
    remark = models.CharField(max_length=128, null=True, blank=True)

    def __str__(self):
        return str(self.color)


class JobImage(models.Model):
    imagename = models.ImageField(upload_to='itemmaster/', blank=True)
    job = models.ForeignKey(Job, related_name='jobimages', on_delete=models.CASCADE)
    created = models.DateTimeField(auto_now_add=True)
    createdby = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT,
                                  related_name='jobimagecreated')
    edited = models.DateTimeField(auto_now=True)
    editedby = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name='jobimageedited')


class JobItemAttribute(models.Model):
    item_attirbuate = models.ForeignKey(AttributeMaster, on_delete=models.PROTECT, related_name="jobitemattribute")
    job = models.ForeignKey(Job, related_name='jobitemattribute', on_delete=models.CASCADE)
    attri_value = models.CharField(max_length=32)

    def __str__(self):
        return f'{self.item_attirbuate} = {self.attri_value}'


class JobCoa(models.Model):
    from coa.models import StdParameter

    job = models.ForeignKey(Job, related_name='jobcoa', on_delete=models.PROTECT)
    standard_parameter = models.ForeignKey(StdParameter, on_delete=models.PROTECT)
    value = models.CharField(max_length=128)


class JobChangeLog(models.Model):
    job = models.ForeignKey(Job, related_name='change_logs', on_delete=models.CASCADE)
    field_name = models.CharField(max_length=64)
    old_value = models.TextField(null=True, blank=True)
    new_value = models.TextField(null=True, blank=True)
    changed_by = models.ForeignKey(User, on_delete=models.PROTECT, null=True, blank=True)
    changed_at = models.DateTimeField(auto_now_add=True)
    action = models.CharField(
        max_length=8,
        choices=[('create', 'Create'), ('update', 'Update'), ('delete', 'Delete')],
        default='update',
    )

    class Meta:
        ordering = ['-changed_at']
        indexes = [
            models.Index(fields=['job', '-changed_at']),
        ]

    def __str__(self):
        return f"{self.job_id} • {self.field_name} • {self.changed_at:%Y-%m-%d %H:%M}"
